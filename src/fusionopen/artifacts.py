"""Private, content-addressed objects. SQLite holds metadata and the active storage pointer."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import uuid

from . import config, exe, ledger, worktree

CHUNK = 384 * 1024
MAX_SOURCE = 256 * 1024**2
MARKER = ".fusionopen-volume"


def _root(db):
    row = db.execute("select v from kv where k='artifact_volume'").fetchone()
    if row:
        volume = json.loads(row[0])
        root = Path(volume["path"])
        if not (root / MARKER).is_file() or (root / MARKER).read_text() != volume["id"]:
            raise ValueError("configured artifact volume is offline or changed")
    else:
        root = config.home() / "artifacts"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def _blob(root, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("invalid SHA-256")
    return root / digest[:2] / digest


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _place(source, root, digest):
    dest = _blob(root, digest)
    if dest.exists():
        if checksum(dest) != digest:
            raise ValueError("stored object failed integrity check")
        return
    dest.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        shutil.copyfile(source, temp)
        if checksum(temp) != digest:
            raise ValueError("source changed or copy failed integrity check")
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


def _save(db, project, kind, name, digest, size, revision=None, request=None, turn=None):
    aid = "file-" + uuid.uuid4().hex[:16]
    db.execute("insert into artifacts values(?,?,?,?,?,?,?,?,?,?)",
               (aid, project, kind, name, digest, size, revision, request, turn, time.time()))
    return aid


def add(project, file, kind="asset"):
    if project not in config.load_projects() or kind not in ("asset", "build", "checkpoint", "evidence"):
        raise ValueError("choose a registered project and supported artifact kind")
    path = Path(file)
    if path.is_symlink() or not path.is_file():
        raise ValueError("choose a regular file")
    with ledger.db() as db:
        volume = _root(db)
    digest = checksum(path)
    _place(path, volume, digest)
    with ledger.db(write=True) as db:
        if _root(db) != volume:
            raise ValueError("volume moved, repeat the import")
        return _save(db, project, kind, path.name, digest, _blob(volume, digest).stat().st_size)


def lookup(db, aid, project):
    row = db.execute("select * from artifacts where id=? and project=?", (aid, project)).fetchone()
    if not row:
        raise ValueError("unknown object for this project")
    return dict(row)


def listing(project=None):
    with ledger.db() as db:
        return [dict(x) for x in db.execute("""select * from artifacts where kind!='source'
            and (? is null or project=?) order by created desc limit 100""", (project, project))]


def status():
    with ledger.db() as db:
        count, size = db.execute("select count(*),coalesce(sum(size),0) from artifacts").fetchone()
        try:
            root = _root(db)
            return dict(online=True, path=str(root), free=shutil.disk_usage(root).free, count=count, size=size)
        except (OSError, ValueError):
            return dict(online=False, count=count, size=size)


def export(aid, destination=None):
    with ledger.db() as db:
        row = db.execute("select * from artifacts where id=?", (aid,)).fetchone()
        if not row:
            raise ValueError("unknown artifact")
        src = _blob(_root(db), row["digest"])
    if checksum(src) != row["digest"]:
        raise ValueError("artifact failed SHA-256 verification")
    if destination:
        with src.open("rb") as inp, Path(destination).open("xb") as out:
            shutil.copyfileobj(inp, out)
    return dict(row)


def migrate(directory):
    """Copy to a new, empty directory. Switch only after every object has been verified."""
    target = Path(directory).expanduser().resolve(strict=True)
    if not target.is_dir() or any(target.iterdir()):
        raise ValueError("choose an existing empty directory on the mounted volume")
    with ledger.db() as db:
        old = _root(db).resolve()
        keys = {r[0] for r in db.execute("select distinct digest from artifacts")}
    if target == old or target.is_relative_to(old):
        raise ValueError("use a separate storage directory")
    ident = uuid.uuid4().hex
    with (target / MARKER).open("x") as f:
        f.write(ident)
    for digest in keys:
        _place(_blob(old, digest), target, digest)
    with ledger.db(write=True) as db:
        if (old != _root(db).resolve() or keys != {r[0] for r in db.execute("select distinct digest from artifacts")}
                or db.execute("select 1 from remote_turns where state in ('reserved','running')").fetchone()):
            raise ValueError("storage in use or changed during copy, original still active")
        db.execute("insert or replace into kv values('artifact_volume',?)",
                   (json.dumps(dict(path=str(target), id=ident)),))
    return {"verified": len(keys), "location": str(target)}


def prepare_source(r):
    """Pack the selected commit, trees and blobs only. Exclude refs, history and untracked files."""
    project = config.load_projects()[r["project"]]
    rev = r["revision"]
    if not rev or project.isolation != "worktree" or worktree.revision(project, rev) != rev:
        raise ValueError("a pinned Git commit is required")
    cmd = [exe.git(), "--no-replace-objects", "-C", str(project.path)]
    def git(*args):
        return subprocess.check_output([*cmd, *args], timeout=90)
    ids = {rev.encode(), git("rev-parse", rev + "^{tree}").strip()}
    size = 0
    for line in git("ls-tree", "-rtlz", rev).split(b"\0"):
        if not line:
            continue
        fields, name = line.split(b"\t", 1)
        mode, kind, sha, length = fields.split()
        if kind == b"tree":
            ids.add(sha)
            continue
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError("sync-check requires a plain tree without symlinks or submodules")
        if re.search(rb"(^|/)(\.env($|\.)|id_rsa$|id_ed25519$)|\.(key|pem|pfx|p12)$", name, re.I):
            raise ValueError("sensitive filename in source snapshot, inspect the commit")
        size += int(length)
        if size > MAX_SOURCE or len(ids) > 100000:
            raise ValueError("source exceeds 256 MiB or 100,000 objects, use separate assets")
        ids.add(sha)
    with ledger.db() as db:
        root = _root(db)
    with tempfile.TemporaryDirectory(dir=config.home()) as temp:
        path = Path(temp) / "snapshot.pack"
        with path.open("wb") as f:
            subprocess.run([*cmd, "pack-objects", "--stdout"], stdout=f, input=b"\n".join(sorted(ids))+b"\n",
                           check=True, timeout=120)
        digest = checksum(path)
        _place(path, root, digest)
        return (root, digest, path.stat().st_size)


def attach_source(db, r, prepared):
    root, digest, size = prepared
    if root != _root(db):
        raise ValueError("storage moved, review again")
    return _save(db, r["project"], "source", "snapshot.pack", digest, size, r["revision"], r["id"])


def chunk(db, r, spec, aid, offset):
    if not aid or aid not in (spec.get("source"), spec.get("asset")):
        raise PermissionError("outside assigned files")
    item = lookup(db, aid, r["project"])
    if type(offset) is not int or not 0 <= offset <= item["size"]:
        raise ValueError("invalid offset")
    with _blob(_root(db), item["digest"]).open("rb") as f:
        f.seek(offset)
        block = f.read(CHUNK)
    return {"data": base64.b64encode(block).decode("ascii")}


def upload(db, r, spec, turn, offset, data, digest, name):
    """One opt-in result per turn. No remote paths, extraction or implicit publication."""
    cap = spec["return_mb"] * 1024**2
    if (not cap or not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", name)
            or type(offset) is not int or not isinstance(data, str)):
        raise ValueError("invalid output or no return budget")
    prior = db.execute("select * from artifacts where turn=?", (turn,)).fetchone()
    if prior:
        if prior["digest"] != digest:
            raise ValueError("turn already returned a different result")
        return {"id": prior["id"], "offset": prior["size"]}
    root = _root(db)
    dest = _blob(root, digest)
    tmp = root / (turn + ".partial")
    block = base64.b64decode(data, validate=True)
    if len(block) > CHUNK or offset + len(block) > cap:
        raise ValueError("output exceeds budget")
    if offset != (tmp.stat().st_size if tmp.exists() else 0):
        raise ValueError("wrong upload offset")
    if block:
        with tmp.open("ab") as f:
            f.write(block)
        return {"offset": offset + len(block)}
    if not offset or checksum(tmp) != digest:
        tmp.unlink(missing_ok=True)
        raise ValueError("upload failed integrity check")
    dest.parent.mkdir(mode=0o700, exist_ok=True)
    os.replace(tmp, dest)
    aid = _save(db, r["project"], "build", name, digest, offset, r["revision"], r["id"], turn)
    return {"offset": offset, "id": aid}


def discard_partial(db, turn):
    try:
        (_root(db) / (turn + ".partial")).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass
