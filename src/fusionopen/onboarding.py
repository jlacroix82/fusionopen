"""Owner-issued, single-use invitations and performance hints for portable workers."""
from __future__ import annotations

import base64
import hashlib
from importlib import resources
import io
import json
import os
from pathlib import Path
import re
import secrets
import time

from . import config, edge, ledger

TTL = 600
MAX_ATTEMPTS = 3


def worker():
    return resources.files("fusionopen").joinpath("edge.py").read_bytes()


def _endpoint(db):
    row = db.execute("select v from kv where k='worker_endpoint'").fetchone()
    info = json.loads(row[0]) if row and row[0] else None
    if not isinstance(info, dict) or set(info) != {"url", "pin"}:
        raise ValueError("start the private relay first")
    return info


def issue(project, capabilities):
    import segno
    if not isinstance(project, str) or project not in config.load().projects:
        raise ValueError("select a registered project")
    if (not isinstance(capabilities, list) or "probe" not in capabilities or
            any(tag not in edge.TASKS for tag in capabilities) or len(set(capabilities)) != len(capabilities)):
        raise ValueError("choose probe and optional edge tasks")
    tags = sorted(capabilities)
    now = int(time.time())
    invite, public_id = secrets.token_hex(24), secrets.token_hex(10)
    with ledger.db(write=True) as db:
        db.execute("delete from edge_invites where expires<=?", (now,))
        if db.execute("select count(*) from edge_invites").fetchone()[0] >= 32:
            raise ValueError("cancel unused invitations or wait for expiry")
        endpoint = _endpoint(db)
        data = dict(**endpoint, invite=invite, project=project, capabilities=tags, expires=now + TTL)
        code = edge.VERSION + json.dumps(data, separators=(",", ":"))
        edge.decode(code)
        db.execute("insert into edge_invites values(?,?,?,?,?,?)",
                   (hashlib.sha256(invite.encode()).hexdigest(), public_id, project, json.dumps(tags),
                    json.dumps(endpoint, sort_keys=True), data["expires"]))
    buf = io.BytesIO()
    segno.make(code, micro=False, error="m").save(buf, kind="png", scale=5, border=4)
    return dict(id=public_id, code=code, expires=data["expires"], qr=base64.b64encode(buf.getvalue()).decode())


def status(id):
    if not isinstance(id, str) or not re.fullmatch("[a-f0-9]{20}", id):
        raise ValueError("invalid invitation ID")
    with ledger.db() as db:
        row = db.execute("select expires from edge_invites where id=?", (id,)).fetchone()
        return {"remaining": max(0, int(row["expires"] - time.time())) if row else 0}


def cancel(id):
    if not isinstance(id, str) or not re.fullmatch("[a-f0-9]{20}", id):
        raise ValueError("invalid invitation ID")
    with ledger.db(write=True) as db:
        return {"cancelled": bool(db.execute("delete from edge_invites where id=?", (id,)).rowcount)}


def _timings(sample):
    if (not isinstance(sample, dict) or set(sample) != set(edge.TASKS[1:]) or
            any(type(v) is not int or not 1 <= v <= 10_000_000 for v in sample.values())):
        raise ValueError("invalid benchmark measurements")
    return json.dumps(sample, sort_keys=True)


def join(token, name, project, capabilities, invite, benchmark, hardware):
    from . import team
    if (not isinstance(invite, str) or not re.fullmatch("[a-f0-9]{48}", invite)
            or not isinstance(capabilities, list) or any(tag not in edge.TASKS for tag in capabilities)
            or capabilities != sorted(set(capabilities))):
        raise ValueError("invalid edge invitation")
    spec = {"hardware": hardware} if hardware is not None else {}
    return team.enroll(name, project, capabilities, token, spec,
                       invitation=invite, benchmark=benchmark)


def redeem(db, did, project, tags, invite, benchmark):
    """Run in the very same write transaction as credential registration."""
    endpoint = json.dumps(_endpoint(db), sort_keys=True)
    token_hash = hashlib.sha256(invite.encode()).hexdigest()
    changed = db.execute("""delete from edge_invites where digest=? and project=? and capabilities=?
                            and endpoint=? and expires>?""",
                         (token_hash, project, json.dumps(tags), endpoint, time.time()))
    if not changed.rowcount or project not in config.load().projects:
        raise PermissionError("invalid or expired invitation")
    db.execute("insert into edge_profiles(device) values(?)", (did,))
    if benchmark is not None:
        publish(db, did, benchmark)


def publish(db, did, benchmark):
    db.execute("update edge_profiles set benchmark=?,measured=? where device=?",
               (_timings(benchmark), time.time(), did))


def sleep(db, did, seconds):
    if type(seconds) is not int or (seconds != 0 and not 30 <= seconds <= 86400):
        raise ValueError("invalid wake interval")
    db.execute("update edge_profiles set sleeping=1,next_wake=? where device=?",
               (time.time() + seconds if seconds else None, did))


def summary(row):
    if not row or row["sleeping"] is None:
        return None
    return dict(sleeping=bool(row["sleeping"]), next_wake=row["next_wake"], measured=row["measured"],
                microseconds=json.loads(row["benchmark"]) if row["benchmark"] else None)


def _issue(args):
    item = issue(args.project, args.offer.split(","))
    try:
        with os.fdopen(os.open(args.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(item["code"].encode())
    except BaseException:
        cancel(item["id"])
        raise
    print(ledger.dumps({k: item[k] for k in ("id", "expires")}))


def _export(args):
    with Path(args.file).open("xb") as f:
        f.write(worker())


def commands(sub):
    actions = edge.commands(sub.add_parser("edge", help="portable worker, invitations and benchmarks"))
    export = actions.add_parser("export", help="write the standalone Python worker")
    export.add_argument("file")
    export.set_defaults(fn=_export)
    invite = actions.add_parser("invite", help="write a single-use invitation to a new private file")
    invite.add_argument("project")
    invite.add_argument("--offer", default="probe")
    invite.add_argument("--file", required=True)
    invite.set_defaults(fn=_issue)
    revoke = actions.add_parser("cancel", help="invalidate an unused invitation")
    revoke.add_argument("id")
    revoke.set_defaults(fn=lambda a: print(ledger.dumps(cancel(a.id))))
