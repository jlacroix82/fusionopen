"""Private Studio checkpoints, scoped artifacts and owner-reviewed visual evidence."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from . import artifacts, config, exe, features, ledger, peer, studio, team

MAX_PREVIEW = 96 * 1024**2


def library(con, board):
    files = [dict(row) for row in con.execute("""select a.id,a.name,a.kind,a.digest,a.size,f.revision,f.label
        from studio_files f join artifacts a on f.artifact=a.id where f.board=? order by f.rowid""", (board,))]
    pairs = [dict(row) for row in con.execute("select * from studio_pairs where board=? order by rowid desc", (board,))]
    saves = [dict(row) for row in con.execute("""select id,revision,created from studio_saves
                                 where board=? order by created desc limit 30""", (board,))]
    return dict(files=files, pairs=pairs if features.enabled("visual_qa", con) else [], saves=saves)


def link(board, aid, label, revision):
    """A label is a human provenance claim, not proof of what a capture depicts."""
    label = studio._text(label, 180)
    obj = artifacts.export(aid)
    with ledger.db(write=True) as con:
        b = studio._row(con, board)
        known = {b["base"], b["head"]} | {i["integrated"] for i in studio._items(con, board)}
        if not revision or revision not in known or obj["project"] != b["project"] or obj["kind"] == "source":
            raise ValueError("select a non-source object from this project and a known board revision")
        if con.execute("select 1 from studio_files where board=? and artifact=?", (board, aid)).fetchone():
            raise ValueError("already attached")
        con.execute("insert into studio_files values(?,?,?,?)", (board, aid, revision, label))
        studio.event(con, board, "attached", aid + " · " + label)
    return aid


def _preview(con, board, aid):
    features.require("visual_qa", con)
    row = con.execute("""select a.* from studio_files f join artifacts a on f.artifact=a.id
        join studios b on b.id=f.board and b.project=a.project
        where f.board=? and f.artifact=? and a.kind='evidence'""", (board, aid)).fetchone()
    if not row or not 0 < row["size"] <= MAX_PREVIEW:
        raise ValueError("choose linked evidence up to 96 MiB")
    path = artifacts._blob(artifacts._root(con), row["digest"])
    with path.open("rb") as stream:
        data = stream.read(MAX_PREVIEW + 1)
    if len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["digest"]:
        raise ValueError("evidence changed")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "image/png"
    if data[4:8] == b"ftyp":
        return data, "video/mp4"
    raise ValueError("use a PNG or MP4 capture")


def pair(board, before, after, protocol):
    pid = "pair-" + uuid.uuid4().hex[:12]
    with ledger.db() as con:
        a, b = (_preview(con, board, x) for x in (before, after))
        if a[1] != b[1] or a[0] == b[0]:
            raise ValueError("choose two different captures of the same media type")
    with ledger.db(write=True) as con:
        con.execute("insert into studio_pairs values(?,?,?,?,?,null,null)",
                    (pid, board, before, after, studio._text(protocol, 600)))
        studio.event(con, board, "comparison", pid)
    return pid


def preview(pid, side):
    features.require("visual_qa")
    if side not in ("before", "after"):
        raise ValueError("unknown side")
    with ledger.db() as con:
        row = con.execute("select * from studio_pairs where id=?", (pid,)).fetchone()
        if not row:
            raise ValueError("unknown comparison")
        return _preview(con, row["board"], row[side + "_id"])


def judge(pid, decision, reason):
    if decision not in ("before", "after", "tie", "inconclusive"):
        raise ValueError("choose before, after, tie or inconclusive")
    reason = studio._text(reason, 600)
    for side in ("before", "after"):
        preview(pid, side)
    with ledger.db(write=True) as con:
        if not con.execute("update studio_pairs set decision=? where id=? and decision is null", (decision, pid)).rowcount:
            raise ValueError("comparison already reviewed")
        pair_row = con.execute("select * from studio_pairs where id=?", (pid,)).fetchone()
        board = pair_row["board"]
        b = studio._row(con, board)
        nid = team._id("note")
        source = "Studio " + board + " / " + pid + " / " + pair_row["before_id"] + " vs " + pair_row["after_id"]
        con.execute("insert into project_notes values(?,?,?,?,?,?,?,?)",
                    (nid, b["project"], "Visual review (" + decision + "): " + reason, pair_row["protocol"],
                     source, "owner", "proposed", time.time()))
        team._event(con, b["project"], nid, "memory.proposed")
        con.execute("update studio_pairs set note=? where id=?", (nid, pid))
        studio.event(con, board, "owner." + decision, reason)
    return nid


def lesson(board, job, summary):
    """A successful or failed attempt is a citation, never automatic project policy."""
    b = studio.report(board)
    rows = b["jobs"] + (b["swarm"] or {}).get("briefs", [])
    if not any(i["job"] == job and i["state"] in ("done", "retired") for i in rows):
        raise ValueError("select a completed assignment on this board")
    return team.remember(b["project"], summary, f"Studio {board} / job {job}", proposal=True)


def _json(data):
    return json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False).encode()


def checkpoint(board, next_step):
    b = studio._report(board, limit=100)
    p = studio.validate(config.load(), b)
    del b["scope"]
    sid = "save-" + uuid.uuid4().hex[:12]
    request = dict(id=sid, project=p.name, revision=b["head"])
    prepared = artifacts.prepare_source(request)
    for f in b["library"]["files"]:
        artifacts.export(f["id"])
    # Never recursively embed prior saves. The handoff conveys information, not execution rights.
    del b["library"]["saves"]
    created = time.time()
    manifest = dict(version=1, id=sid, created=created, board=b, pack_sha256=prepared[1],
                    next_step=studio._text(next_step, 1000), authority="read-only handoff, confirm ownership at coordinator")
    encoded = _json(manifest)
    with ledger.db(write=True) as con:
        if studio._row(con, board)["head"] != b["head"]:
            raise ValueError("board advanced during capture, retry")
        aid = artifacts.attach_source(con, request, prepared)
        con.execute("insert into studio_saves values(?,?,?,?,?,?)",
                    (sid, board, b["head"], encoded.decode(), aid, created))
        studio.event(con, board, "checkpoint", sid + " · " + next_step[:300])
    return dict(id=sid, revision=b["head"], sha256=hashlib.sha256(encoded).hexdigest())


def export(sid, directory, include_files=False):
    with ledger.db() as con:
        row = con.execute("select * from studio_saves where id=?", (sid,)).fetchone()
        if not row:
            raise ValueError("unknown checkpoint")
        manifest = json.loads(row["manifest"])
    target = Path(directory).absolute()
    target.mkdir(mode=0o700)
    artifacts.export(row["bundle"], target / "project.pack")
    if include_files:
        for f in manifest["board"]["library"]["files"]:
            artifacts.export(f["id"], target / f["id"])
    # The manifest is the completion marker and is written last.
    encoded = _json(manifest)
    (target / "handoff.json").write_bytes(encoded)
    return dict(id=sid, directory=str(target), sha256=hashlib.sha256(encoded).hexdigest())


def restore(directory, digest, destination, *, bare=False):
    """Verify a trusted handoff in isolation. Never update existing repositories or queue state."""
    source = Path(directory).resolve(strict=True)
    manifest = source / "handoff.json"
    pack = source / "project.pack"
    if manifest.is_symlink() or pack.is_symlink() or manifest.stat().st_size > 16 * 1024**2:
        raise ValueError("invalid checkpoint")
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("checkpoint manifest mismatch")
    record = json.loads(raw)
    b = record["board"]
    if record["version"] != 1 or artifacts.checksum(pack) != record["pack_sha256"]:
        raise ValueError("checkpoint version or source mismatch")
    missing = []
    for f in b["library"]["files"]:
        if not re.fullmatch(r"file-[0-9a-f]{16}", f["id"]):
            raise ValueError("invalid artifact identifier")
        candidate = source / f["id"]
        if candidate.is_symlink() or (candidate.exists() and artifacts.checksum(candidate) != f["digest"]):
            raise ValueError("artifact mismatch")
        if not candidate.exists():
            missing.append(f["id"])
    dest = Path(destination).absolute()
    if dest.exists() or dest.is_symlink():
        raise ValueError("use a new destination")
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        path = Path(scratch) / "project"
        path.mkdir(mode=0o700)
        private = Path(scratch) / "snapshot.pack"
        shutil.copyfile(pack, private)
        if artifacts.checksum(private) != record["pack_sha256"]:
            raise ValueError("pack changed")
        peer._checkout(path, private, b["head"])
        if bare:
            gitdir = path / ".git"
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
            for args in (["config", "core.bare", "true"], ["update-ref", "refs/heads/main", b["head"]],
                         ["symbolic-ref", "HEAD", "refs/heads/main"], ["fsck", "--no-dangling"]):
                subprocess.run([exe.git(), "--git-dir", str(gitdir), *args], env=env, check=True,
                               capture_output=True, timeout=90)
            path = gitdir
        if dest.exists() or dest.is_symlink():
            raise ValueError("destination changed")
        path.rename(dest)
    return dict(revision=b["head"], next_step=record["next_step"], missing=missing, bare=bare,
                authority="Check current assignment ownership with the coordinator before execution.")
