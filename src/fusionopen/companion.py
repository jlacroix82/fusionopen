"""Project-scoped grants, reports and explicit publication for companion clients."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import time
import uuid

from . import features
from . import artifacts, config, coordinator, insights, ledger, team

BROWSER = "browser"
MCP = "mcp"
EXTRAS = {"usage", "media", "review", "directions", "choices", "chat", "control"}


def _binding(project):
    p = config.load_projects().get(project)
    if not p:
        raise ValueError("unknown project")
    return hashlib.sha256(str(p.path.resolve()).encode()).hexdigest()


def _id():
    return uuid.uuid4().hex


def _digest(token):
    if not isinstance(token, str) or len(token) != 43 or not token.isascii():
        raise PermissionError
    return hashlib.sha256(token.encode()).hexdigest()


def _log(db, project, subject, action, target=None):
    db.execute("insert into companion_log(project,subject,action,target,created) values(?,?,?,?,?)",
               (project, subject, action, target, time.time()))


def issue(project, label, client, scopes=(), hours=24, board="", profile=""):
    if (client not in (MCP, BROWSER) or not isinstance(scopes, (tuple, list))
            or not all(isinstance(x, str) and x in EXTRAS for x in scopes)
            or (client == MCP and set(scopes) - {"usage", "media"})
            or not isinstance(board, str) or not isinstance(profile, str)
            or bool(board) != ("control" in scopes) or bool(profile) != ("chat" in scopes)):
        raise ValueError("choose a browser or read-only MCP grant and valid permissions")
    if type(hours) is not int or not 1 <= hours <= 720:
        raise ValueError("choose 1 to 720 hours")
    label = team._text(label, 64)
    now, gid, key = int(time.time()), _id(), secrets.token_urlsafe(32)
    expires = now + hours * 3600
    with ledger.db(write=True) as db:
        if "media" in scopes:
            features.require("media_sharing", db)
        db.execute("insert into companion_keys values(?,?,?,?,?,?,?,?,?,null)",
                   (gid, project, _binding(project), label, client, json.dumps(sorted(set(scopes))),
                    _digest(key), now, expires))
        if board or profile:
            from . import mobile
            mobile.bind(db, gid, project, board, profile)
        _log(db, project, gid, "issued")
    return {"id": gid, "key": key, "expires": expires}


def revoke(project, grant):
    with ledger.db(write=True) as db:
        if not db.execute("update companion_keys set revoked=? where id=? and project=? and revoked is null",
                          (int(time.time()), grant, project)).rowcount:
            raise ValueError("unknown or revoked grant")
        db.execute("delete from companion_sessions where grant_id=?", (grant,))
        _log(db, project, grant, "revoked")
    return {"revoked": True}


def authorize(db, token, client, *, session=False, need=None):
    now = int(time.time())
    if session:
        if client != BROWSER:
            raise PermissionError
        row = db.execute("""select k.* from companion_keys k join companion_sessions s on s.grant_id=k.id
            where s.digest=? and s.expires>?""", (_digest(token), now)).fetchone()
    else:
        row = db.execute("select * from companion_keys where digest=?", (_digest(token),)).fetchone()
    if not row or row["client"] != client or row["revoked"] is not None or row["expires"] <= now:
        raise PermissionError
    try:
        binding = _binding(row["project"])
    except (ValueError, OSError):
        raise PermissionError from None
    scopes = json.loads(row["scopes"])
    if "media" in scopes and not features.enabled("media_sharing", db):
        scopes.remove("media")
    if binding != row["binding"] or (need and need not in scopes):
        raise PermissionError
    return dict(id=row["id"], project=row["project"], scopes=scopes, expires=row["expires"])


def login(token):
    sid = secrets.token_urlsafe(32)
    now = int(time.time())
    with ledger.db(write=True) as db:
        g = authorize(db, token, BROWSER)
        until = min(now + 8 * 3600, g["expires"])
        db.execute("delete from companion_sessions where expires<=? or grant_id=?", (now, g["id"]))
        db.execute("insert into companion_sessions values(?,?,?)", (_digest(sid), g["id"], until))
        _log(db, g["project"], g["id"], "signed in")
    return sid, until - now


def logout(sid):
    with ledger.db(write=True) as db:
        db.execute("delete from companion_sessions where digest=?", (_digest(sid),))


def _check_media(db, obj):
    if obj["kind"] != "evidence" or not 0 < obj["size"] <= 1024**3:
        raise ValueError("choose PNG or MP4 evidence up to 1 GiB")
    path = artifacts._blob(artifacts._root(db), obj["digest"])
    if path.is_symlink() or not path.is_file() or path.stat().st_size != obj["size"]:
        raise ValueError("missing or changed capture")
    with path.open("rb") as f:
        head = f.read(32)
        f.seek(0)
        if hashlib.file_digest(f, "sha256").hexdigest() != obj["digest"]:
            raise ValueError("capture failed verification")
    if head.startswith(b"\x89PNG\r\n\x1a\n") and head[12:16] == b"IHDR":
        return path, "image/png"
    if head[4:8] == b"ftyp" and head[8:12] in (b"isom", b"iso2", b"iso4", b"iso5", b"iso6",
                                              b"mp41", b"mp42", b"avc1", b"M4V ", b"MSNV"):
        return path, "video/mp4"
    raise ValueError("only PNG and MP4 evidence is supported")


def publish(project, artifact, title):
    """Only the owner can share a particular evidence object. No directory access."""
    features.require("media_sharing")
    title = team._text(title, 100)
    _binding(project)
    with ledger.db() as db:
        obj = artifacts.lookup(db, artifact, project)
        _, mime = _check_media(db, obj)
    ident = _id()
    with ledger.db(write=True) as db:
        features.require("media_sharing", db)
        if obj != artifacts.lookup(db, artifact, project):
            raise ValueError("capture changed")
        if not db.execute("insert or ignore into companion_media values(?,?,?,?,?,?,?)",
                          (ident, project, artifact, title, mime, obj["digest"], time.time())).rowcount:
            raise ValueError("already shared")
        _log(db, project, ident, "shared")
    return {"id": ident}


def withdraw(project, media):
    with ledger.db(write=True) as db:
        if not db.execute("delete from companion_media where project=? and id=?", (project, media)).rowcount:
            raise ValueError("unknown publication")
        _log(db, project, media, "withdrawn")
    return {"withdrawn": True}


def capture(sid, media):
    with ledger.db() as db:
        g = authorize(db, sid, BROWSER, session=True, need="media")
        row = db.execute("select * from companion_media where project=? and id=?",
                         (g["project"], media)).fetchone()
        if not row:
            raise ValueError("unknown capture")
        obj = artifacts.lookup(db, row["artifact"], g["project"])
        if obj["digest"] != row["digest"]:
            raise ValueError("changed capture")
        path, mime = _check_media(db, obj)
        if mime != row["mime"]:
            raise ValueError("capture format changed")
        return path, mime


def _catalog(db, project, *, owner=False):
    if not features.enabled("media_sharing", db):
        return []
    rows = db.execute("""select m.id,m.title,m.created,m.mime,a.size,a.id artifact
        from companion_media m join artifacts a on a.id=m.artifact and a.digest=m.digest
        where a.kind='evidence' and m.project=? and a.project=m.project order by m.created desc""", (project,))
    if owner:
        return [dict(r) for r in rows]
    return [{k: r[k] for k in ("id", "title", "created", "mime", "size")} for r in rows.fetchmany(24)]


def owner(project):
    with ledger.db() as db:
        keys = [dict(r) | {"scopes": json.loads(r["scopes"])} for r in db.execute("""
            select id,client,label,created,scopes,expires,revoked from companion_keys
            where project=? order by created desc,rowid desc""", (project,))]
        events = [dict(r) for r in db.execute("""select action,subject,target,created from companion_log
            where project=? order by seq desc limit 30""", (project,))]
        media = _catalog(db, project, owner=True)
        rounds = [dict(r) for r in db.execute("""select s.board,s.worker,s.state from swarms s
            join studios b on b.id=s.board where b.project=? and b.state='draft'
            and s.state in ('draft','paused','running')""", (project,))]
        advisors = [dict(r) for r in db.execute(
            "select id,name,worker from specialists where project=? and kind='ask'", (project,))]
    return dict(keys=keys, events=events, media=media, rounds=rounds, advisors=advisors)


def _overview(db, project):
    """Select public fields explicitly. The owner briefing and job payloads span trust boundaries."""
    active = dict(db.execute("""select state,count(*) from (select case
        when state='running' and (heartbeat is null or heartbeat<?) then 'uncertain' else state end state
        from jobs where project=? and state in ('running','queued','uncertain','deciding')) group by state""",
        (time.time() - coordinator.STALE, project)))
    boards = [dict(r) for r in db.execute("""select b.id,b.state,b.head,
        count(i.id) items,coalesce(sum(i.state='integrated'),0) integrated,coalesce(sum(i.state='held'),0) held
        from studios b left join studio_items i on i.studio=b.id
        where b.project=? group by b.id order by b.created desc limit 12""", (project,))]
    recent = [dict(r) for r in db.execute("""select id,status,pattern,finished from runs
        where project=? and finished is not null order by finished desc limit 12""", (project,))]
    reviews = db.execute("""select count(*) from handoffs where project=? and state='review'
        and parent is null""", (project,)).fetchone()[0]
    return dict(project=project, as_of=time.time(), jobs=active, boards=boards, recent=recent, reviews=reviews)


def _review(r):
    fields = {key: r[key] for key in ("id", "capability", "need", "criteria", "evidence", "updated", "revision")}
    version = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    return dict(**fields, version=version)


def decide(sid, request, version, action):
    """Only close a reviewed top-level result. A child decision could restart work."""
    if action not in ("accept", "decline"):
        raise ValueError("invalid action")
    with ledger.db(write=True) as db:
        g = authorize(db, sid, BROWSER, session=True, need="review")
        r = db.execute("""select * from handoffs where id=? and project=? and parent is null and state='review'""",
                       (request, g["project"])).fetchone()
        if not r or version != _review(r)["version"]:
            raise ValueError("this result changed or was already reviewed")
        state = "complete" if action == "accept" else "declined"
        team._transition(db, r, state)
        _log(db, g["project"], g["id"], action, request)
    return {"state": state}


def _usage(db, project, hours):
    from . import inference, research
    data = insights.usage(db, project, hours)
    if plan := inference.companion_report(db, project):
        data["inference"] = plan
    if summary := research.companion_report(db, project):
        data["research"] = summary
    return data


def read(sid, hours=24):
    with ledger.db() as db:
        db.execute("begin")
        g = authorize(db, sid, BROWSER, session=True)
        project = g["project"]
        out = _overview(db, project) | {"scopes": g["scopes"]}
        if "usage" in g["scopes"]:
            out["usage"] = _usage(db, project, hours)
        if "media" in g["scopes"]:
            out["media"] = _catalog(db, project)
        if "review" in g["scopes"]:
            out["pending"] = [_review(r) for r in db.execute("""select * from handoffs where project=?
                and parent is null and state='review' order by updated limit 20""", (project,))]
        if set(g["scopes"]) & {"directions", "choices", "control", "chat"}:
            from . import mobile
            out["studio"] = mobile.report(db, g)
        return out


def mcp_report(token, kind, hours=24):
    with ledger.db() as db:
        db.execute("begin")
        g = authorize(db, token, MCP, need=None if kind == "status" else kind)
        project = g["project"]
        if kind == "usage":
            from . import research_study
            result = _usage(db, project, hours)
            if "research" in result:
                result["research"] = research_study.compact(result["research"])
            return result
        if kind == "media":
            return dict(project=project, captures=_catalog(db, project))
        if kind == "status":
            return _overview(db, project)
        raise PermissionError


def _issue_file(a):
    # Never print a usable credential to stdout or accept it in command arguments.
    with os.fdopen(os.open(Path(a.file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        info = issue(a.project, a.label, a.client, a.allow, a.hours, a.board, a.profile)
        try:
            f.write(info.pop("key"))
            f.flush()
        except OSError:
            revoke(a.project, info["id"])
            raise
    print(ledger.dumps(info))


def _serve(a):
    try:
        from .companion_http import serve
    except ImportError as e:
        raise RuntimeError("install fusionopen[companion] from the Python wheel to serve remote clients") from e
    serve(a.bind, a.port, a.origin, a.cert, a.key)


def commands(sub):
    ops = sub.add_parser("companion", help="private browser and Cherry MCP access").add_subparsers(required=True)
    cmd = ops.add_parser("serve")
    cmd.add_argument("--bind", default="127.0.0.1")
    cmd.add_argument("--port", type=int, default=8776)
    cmd.add_argument("--origin", help="exact HTTPS origin for the client")
    cmd.add_argument("--cert")
    cmd.add_argument("--key", help="path to the TLS private key")
    cmd.set_defaults(fn=_serve)
    cmd = ops.add_parser("issue")
    cmd.add_argument("project")
    cmd.add_argument("label")
    cmd.add_argument("--client", choices=[BROWSER, MCP], required=True)
    cmd.add_argument("--allow", choices=sorted(EXTRAS), action="append", default=[])
    cmd.add_argument("--hours", type=int, default=24)
    cmd.add_argument("--board", default="", help="exact prepared proposal board for control")
    cmd.add_argument("--profile", default="", help="pinned local API advice specialist for chat")
    cmd.add_argument("--file", required=True)
    cmd.set_defaults(fn=_issue_file)
    for name, fn, fields in (("list", owner, ()), ("revoke", revoke, ("grant",)),
                             ("publish", publish, ("artifact", "title")), ("withdraw", withdraw, ("media",))):
        cmd = ops.add_parser(name)
        cmd.add_argument("project")
        for field in fields:
            cmd.add_argument(field)
        cmd.set_defaults(fn=lambda a, f=fn, fields=fields: print(
            ledger.dumps(f(a.project, *(getattr(a, k) for k in fields)))))
