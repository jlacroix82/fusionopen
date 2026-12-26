"""Permissioned project actions. No arbitrary queue, shell, file or credential access."""
from __future__ import annotations

import hashlib
import json
import time
import uuid

from . import features
from . import companion, config, coordinator, desk, inference, ledger, studio, swarm


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _round(db, project, board):
    b = studio._row(db, board)
    s = swarm._round(db, board)
    if b["project"] != project or b["state"] != "draft" or s["state"] not in ("draft", "running", "paused"):
        raise ValueError("round not available")
    rows = [tuple(r) for r in db.execute("""select slot,item,subject,role,task,prefix from briefs
                                              where board=? order by slot""", (board,))]
    if not rows:
        raise ValueError("empty proposal round")
    plan = [s["created"], s["scope"], s["revision"], s["minutes"], s["worker"], rows]
    policy = db.execute("select tester,tester_scope,max_tokens,parallel from collaborations where board=?",
                        (board,)).fetchone()
    if policy:
        plan.append(tuple(policy))
    pin = _hash(plan)
    # A completed brief does not change launch authority. Invalidate the button only
    # on a round transition, including a pause/resume back to the same state.
    last = db.execute("""select max(seq) from studio_events where studio=?
                       and kind in ('swarm.draft','swarm.running','swarm.paused','swarm.review')""",
                      (board,)).fetchone()[0]
    return pin, dict(board=board, worker=s["worker"], count=len(rows), minutes=s["minutes"],
                     adaptive=dict(tester=policy[0], max_tokens=policy[2], parallel=policy[3]) if policy else None,
                     revision=s["revision"], state=s["state"], deadline=s["deadline"],
                     version=_hash([pin, last, s["state"], s["deadline"]]))


def _advisor(db, project, profile):
    cfg = config.load()
    s = desk._profile(db, project, profile)
    p = cfg.projects.get(project)
    w = cfg.enabled_workers(p).get(s["worker"]) if p else None
    if (s["kind"] != "ask" or not w or w.type != "api" or not w.pool
            or not inference._local(cfg.providers[w.provider])
            or coordinator.fingerprint(cfg, p, [w.name]) != s["scope"]):
        raise ValueError("choose a current pooled local API advice profile")
    return s["name"]


def bind(db, grant, project, board, profile):
    if profile:
        _advisor(db, project, profile)
    pin = _round(db, project, board)[0] if board else None
    db.execute("insert into companion_targets values(?,?,?,?)", (grant, board, pin, profile))


def _target(db, g):
    return db.execute("select * from companion_targets where grant_id=?", (g["id"],)).fetchone()


def _control(db, g):
    t = _target(db, g)
    pin, details = _round(db, g["project"], t["board"])
    if pin != t["plan"]:
        raise ValueError("prepared proposal round changed")
    return details


def report(db, g):
    scopes, project, out = g["scopes"], g["project"], {}
    if "choices" in scopes:
        out["questions"] = desk.decisions(db, project, pending=True)
    if "directions" in scopes:
        out["messages"] = notes(db, project, g["id"])
    if "chat" in scopes:
        try:
            profile = _target(db, g)["profile"]
            name = _advisor(db, project, profile)
            out["chat"] = {"name": name, **desk.history(db, profile, g["id"])}
        except ValueError:
            out["chat"] = None
    if "control" in scopes:
        try:
            out["round"] = _control(db, g)
        except ValueError:
            out["round"] = None
    return out


def notes(db, project, author=None, pending=False):
    rows = db.execute("""select id,created,message,anchor,reply,answered,target from companion_notes
        where project=? and binding=? and (? is null or author=?) and (?=0 or answered is null)
        order by answered is null desc,created desc limit 40""",
                      (project, companion._binding(project), author, author, pending))
    return [dict(r) | {"anchor": json.loads(r["anchor"]) if r["anchor"] else None} for r in rows]


def inbox(project):
    with ledger.db() as db:
        return notes(db, project, pending=True)


def _anchor(db, g, data):
    if "media" not in g["scopes"]:
        raise PermissionError
    if not isinstance(data, dict) or set(data) != {"media", "ms", "box"}:
        raise ValueError("invalid mark")
    row = db.execute("""select m.*,a.id artifact_id from companion_media m join artifacts a
        on a.digest=m.digest and a.id=m.artifact and a.project=m.project
        where m.project=? and m.id=? and a.kind='evidence'""", (g["project"], data["media"])).fetchone()
    ms, box = data["ms"], data["box"]
    if (not row or type(ms) is not int or not 0 <= ms <= 86400000
            or (row["mime"] == "image/png" and ms != 0)):
        raise ValueError("missing capture or invalid timestamp")
    if box is not None and (not isinstance(box, list) or len(box) != 4
            or any(type(v) is not int or not 0 <= v <= 10000 for v in box)
            or box[0] >= box[2] or box[1] >= box[3]):
        raise ValueError("invalid region")
    # A client supplies a cue, never a hash, build, path or assertion about evidence.
    links = [dict(r) for r in db.execute("""select f.board,f.revision from studio_files f
        join studios b on b.id=f.board where b.project=? and f.artifact=? limit 8""",
                                          (g["project"], row["artifact"]))]
    return dict(media=row["id"], title=row["title"], digest=row["digest"], ms=ms, box=box, builds=links)


def frame(project, note):
    """Render an owner-requested cue from a still-published verified capture."""
    features.require("media_sharing")
    import io
    import shutil
    from . import artifacts, visual
    with ledger.db() as db:
        row = db.execute("select anchor from companion_notes where project=? and binding=? and id=?",
                         (project, companion._binding(project), note)).fetchone()
        if not row or not row["anchor"]:
            raise ValueError("missing annotation")
        a = json.loads(row["anchor"])
        media = db.execute("select artifact from companion_media where project=? and id=? and digest=?",
                           (project, a["media"], a["digest"])).fetchone()
        if not media:
            raise ValueError("capture no longer shared")
        obj = artifacts.lookup(db, media[0], project)
        if obj["digest"] != a["digest"]:
            raise ValueError("capture changed")
        path, mime = companion._check_media(db, obj)
    if mime == "image/png":
        if obj["size"] > 16 * 1024**2:
            raise ValueError("frame exceeds 16 MiB")
        raw = path.read_bytes()
    else:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise ValueError("install FFmpeg for frame review")
        raw = visual.decode_frame(ffmpeg, path, a["ms"])
    im = visual._image(raw)
    if a["box"]:
        from PIL import ImageDraw
        coords = [int(v * (im.size[i % 2] - 1) / 10000) for i, v in enumerate(a["box"])]
        ImageDraw.Draw(im).rectangle(coords, outline="#72ffbd", width=max(2, im.width // 240))
    im.thumbnail((1280, 720))
    with io.BytesIO() as out:
        im.save(out, "PNG")
        return out.getvalue()


def _note(db, g, data):
    msg = studio._text(data["message"], 2000)
    nonce = studio._text(data["nonce"], 80)
    anchor = json.dumps(_anchor(db, g, data["anchor"])) if data["anchor"] is not None else None
    old = db.execute("select id,message,anchor from companion_notes where author=? and nonce=?",
                     (g["id"], nonce)).fetchone()
    if old:
        if old["message"] != msg or old["anchor"] != anchor:
            raise ValueError("different submission")
        return {"id": old["id"]}
    key = "note-" + uuid.uuid4().hex[:16]
    db.execute("""insert into companion_notes(id,project,binding,author,nonce,created,message,anchor)
                  values(?,?,?,?,?,?,?,?)""", (key, g["project"], companion._binding(g["project"]),
                                              g["id"], nonce, time.time(), msg, anchor))
    return {"id": key}


def reply(project, note, message, item=""):
    """Only an owner or trusted lead can attach a direction to a waiting edit."""
    message = studio._text(message, 1200)
    with ledger.db(write=True) as db:
        row = db.execute("""select * from companion_notes where id=? and project=? and binding=?
                           and answered is null""", (note, project, companion._binding(project))).fetchone()
        if not row:
            raise ValueError("question already answered or missing")
        if item:
            task = db.execute("""select i.studio from studio_items i join studios b on b.id=i.studio
                where i.id=? and i.state='waiting' and b.project=?""", (item, project)).fetchone()
            if not task:
                raise ValueError("choose a waiting edit")
            studio.event(db, task["studio"], "peer.suggestion", message, item=item)
        db.execute("update companion_notes set reply=?,answered=?,target=? where id=?",
                   (message, time.time(), item or None, note))
        companion._log(db, project, "lead", "replied", note)
    return {"id": note, "target": item or None}


_ACTIONS = {
    "answer": ("choices", {"decision", "answer"}),
    "note": ("directions", {"nonce", "message", "anchor"}),
    "ask": ("chat", {"nonce", "prompt"}),
    "round": ("control", {"version", "action"}),
}


def act(sid, data):
    op = data.get("op")
    if not isinstance(op, str) or op not in _ACTIONS:
        raise ValueError("unknown action")
    scope, keys = _ACTIONS[op]
    if set(data) != keys | {"op"} or any(not isinstance(data[k], str) for k in keys - {"anchor"}):
        raise ValueError("invalid fields")
    with ledger.db(write=True) as db:
        g = companion.authorize(db, sid, companion.BROWSER, session=True, need=scope)
        project = g["project"]
        if op == "answer":
            result = desk.resolve(db, project, data["decision"], data["answer"], g["id"])
        elif op == "note":
            result = _note(db, g, data)
        elif op == "ask":
            profile = _target(db, g)["profile"]
            _advisor(db, project, profile)
            result = desk.send(db, project, profile, data["prompt"], data["nonce"], g["id"])
        else:
            r = _control(db, g)
            if data["version"] != r["version"]:
                raise ValueError("old round state")
            if data["action"] == "pause" and r["state"] == "running":
                swarm._state(db, r["board"], "paused")
            elif data["action"] == "launch" and r["state"] in ("draft", "paused"):
                if coordinator._paused(db):
                    raise ValueError("dispatch paused")
                swarm.begin(db, r["board"])
            else:
                raise ValueError("invalid transition")
            result = {"id": r["board"]}
        companion._log(db, project, g["id"], data.get("action", op), result["id"])
        return result
