"""Local render workstations. No model queue, remote commands, or desktop credentials."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import uuid

from . import features
from . import coordinator, hardware, ledger, registry, studio, visual

HEARTBEAT = 45
QUEUE_TTL = 90
RUN_TTL = 300
MEASUREMENT_TTL = 7 * 86400
MAX_BYTES = 48 * 1024**2


def _station(con, name):
    row = con.execute("select * from gpu_stations where name=?", (name,)).fetchone()
    if not row:
        raise ValueError("unknown GPU workstation")
    return dict(row)


def _profile(d):
    return dict(name=d["name"], board=d["board"], revision=d["revision"],
                source=d["source"], **json.loads(d["preset"]))


def _require(con, source):
    features.require("gpu_replay", con)
    if source == "noca":
        features.require("desktop_control", con)


def register(name, board, source, width, height, replay, camera, cues):
    """Pin the only replay this workstation may run. Agent checks its own independent copy."""
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", name) or source not in ("engine", "noca"):
        raise ValueError("use a short workstation name and choose engine or noca")
    if (not all(type(i) is int and 32 <= i <= 8192 for i in (width, height))
            or width * height > 9000000):
        raise ValueError("expected a viewport up to 9 megapixels")
    with ledger.db() as con:
        rev = studio._row(con, board)["head"]
    spec = visual.protocol(board, rev, replay, camera, cues)
    preset = dict(width=width, height=height, replay=spec["replay"], camera=spec["camera"], cues=cues)
    with ledger.db(write=True) as con:
        _require(con, source)
        if (con.execute("select 1 from desktops where name=? collate nocase", (name,)).fetchone()
                or con.execute("select 1 from gpu_stations where name=?", (name,)).fetchone()):
            raise ValueError("workstation already registered")
        if studio._row(con, board)["head"] != rev:
            raise ValueError("board revision changed")
        con.execute("insert into gpu_stations(name,board,revision,preset,source) values(?,?,?,?,?)",
                    (name, board, rev, json.dumps(preset), source))
        studio.event(con, board, "gpu.registered", f"{name} · {source} · {rev[:10]}")
        return _profile(_station(con, name))


def _active(con, name):
    row = con.execute("select * from gpu_runs where station=? and state in ('queued','running')", (name,)).fetchone()
    if row and row["state"] == "queued" and row["created"] + QUEUE_TTL <= time.time():
        return None
    return row


def _fresh(timestamp, ttl):
    return timestamp is not None and 0 <= time.time() - timestamp < ttl


def _status(con, d, b):
    run = _active(con, d["name"])
    if run:
        if run["state"] == "running" and not _fresh(run["started"], RUN_TTL):
            return "uncertain"
        return run["state"]
    if not d["enabled"]:
        return "disabled"
    if b["head"] != d["revision"]:
        return "revision changed"
    if coordinator._paused(con) or b["state"] in ("paused", "expired"):
        return "paused"
    restriction = registry.station_block(con, d["name"])
    if restriction:
        return restriction
    if not d["session"] or not _fresh(d["seen"], HEARTBEAT):
        return "offline"
    if not d["benchmark"] or not _fresh(d["measured"], MEASUREMENT_TTL):
        return "needs benchmark"
    return "ready"


def _public(con, d, b):
    link = con.execute("""select p.data,p.device,v.project from hardware_profiles p join devices v on v.id=p.device
                          where p.station=? and v.state='approved'""", (d["name"],)).fetchone()
    data = json.loads(link["data"]) if link else None
    peer = link["device"] if link and link["project"] == b["project"] else None
    return dict(_profile(d), project=b["project"], state=_status(con, d, b), enabled=bool(d["enabled"]),
                hardware=data, hardware_fresh=hardware.fresh(data), paired_device=peer,
                last_seen=d["seen"], measured=d["measured"],
                benchmark=json.loads(d["benchmark"]) if d["benchmark"] else None)


def listing():
    with ledger.db() as con:
        con.execute("begin")
        if not features.enabled("gpu_replay", con):
            return []
        desktop = features.enabled("desktop_control", con)
        return [_public(con, d, studio._row(con, d["board"]))
                for d in con.execute("select * from gpu_stations order by name")
                if desktop or d["source"] != "noca"]


def _plan(con, board, fps, source, preset):
    if type(fps) is not int or not 1 <= fps <= 240 or source not in ("any", "engine", "noca"):
        raise ValueError("choose 1–240 fps and any, engine or noca")
    _require(con, source)
    b = studio._row(con, board)
    stations = list(con.execute("select * from gpu_stations where board=? and (source!='noca' or ?) order by name",
                                (board, features.enabled("desktop_control", con))))
    choices = {d["name"]: d["preset"] for d in stations}
    if preset is None:
        if len(set(choices.values())) > 1:
            raise ValueError("select a reference workstation for this replay and viewport")
        match = next(iter(choices.values()), None)
    elif preset not in choices:
        raise ValueError("unknown reference workstation for this board")
    else:
        match = choices[preset]
    rows, eligible = [], []
    for d in stations:
        row = _public(con, d, b)
        perf = row["benchmark"]
        if d["preset"] != match:
            reason = "different replay or viewport"
        elif source != "any" and d["source"] != source:
            reason = "wrong capture method"
        elif row["state"] != "ready":
            reason = row["state"]
        elif perf["p95"] * fps > 1_000_000:
            reason = "over frame budget"
        else:
            eligible.append((perf["p95"], perf["p99"], row["name"].lower(), row["name"]))
            reason = "eligible"
        rows.append(dict(row, reason=reason))
    return dict(board=board, fps=fps, budget_ms=round(1000 / fps, 3), source=source,
                selected=min(eligible)[-1] if eligible else None, stations=rows)


def plan(board, fps=60, source="any", preset=None):
    with ledger.db() as con:
        con.execute("begin")
        return _plan(con, board, fps, source, preset)


def _end(con, run, state, detail=None, result=None):
    con.execute("update gpu_runs set state=?,finished=?,detail=?,result=? where id=?",
                (state, time.time(), detail, result, run["id"]))
    studio.event(con, run["board"], "gpu." + state,
                 " · ".join(filter(None, [run["station"], run["kind"], run["id"], detail, result])))


def _expire(con):
    for row in con.execute("select * from gpu_runs where state='queued' and created<=?", (time.time() - QUEUE_TTL,)):
        _end(con, row, "expired", "workstation did not claim in time")


def _enqueue(con, d, kind, target=None):
    rid = "gpu-" + uuid.uuid4().hex[:16]
    con.execute("insert into gpu_runs(id,station,board,revision,kind,state,created,target) "
                "values(?,?,?,?,?,'queued',?,?)", (rid, d["name"], d["board"], d["revision"], kind, time.time(), target))
    studio.event(con, d["board"], "gpu.queued", f"{d['name']} · {kind} · {rid}")
    return dict(id=rid, station=d["name"], kind=kind, state="queued")


def assign(board, fps=60, source="any", preset=None, expected=None):
    """Choose and reserve under a single writer lock. Never silently reroute a preview."""
    with ledger.db(write=True) as con:
        _expire(con)
        chosen = _plan(con, board, fps, source, preset)["selected"]
        if not chosen:
            raise ValueError("no eligible GPU workstation for this request")
        if expected is not None and chosen != expected:
            raise ValueError("workstation selection changed, preview again")
        return _enqueue(con, _station(con, chosen), "capture", fps)


def benchmark(name):
    with ledger.db(write=True) as con:
        _expire(con)
        d = _station(con, name)
        _require(con, d["source"])
        if _status(con, d, studio._row(con, d["board"])) not in ("ready", "needs benchmark"):
            raise ValueError("benchmark requires an online, idle workstation on the current revision")
        return _enqueue(con, d, "benchmark")


def manage(name, action, run_id=None):
    with ledger.db(write=True) as con:
        _expire(con)
        d = _station(con, name)
        if action == "enable":
            _require(con, d["source"])
        active = _active(con, name)
        if action in ("cancel", "recover"):
            state = _status(con, d, studio._row(con, d["board"]))
            if not active or run_id != active["id"] or state != ("queued" if action == "cancel" else "uncertain"):
                raise ValueError("run changed or still active")
            _end(con, active, "cancelled" if action == "cancel" else "recovered")
            if action == "recover":
                con.execute("update gpu_stations set session=null,benchmark=null,measured=null where name=?", (name,))
        elif active:
            raise ValueError("GPU workstation in use")
        elif action == "forget":
            con.execute("update hardware_profiles set station=null where station=?", (name,))
            con.execute("delete from gpu_stations where name=?", (name,))
        elif action in ("enable", "disable"):
            con.execute("update gpu_stations set enabled=? where name=?", (int(action == "enable"), name))
        else:
            raise ValueError("unknown GPU workstation action")
        studio.event(con, d["board"], "gpu." + action, name)


def run_state(row):
    if row["state"] == "queued" and row["created"] + QUEUE_TTL <= time.time():
        return "expired"
    if row["state"] == "running" and not _fresh(row["started"], RUN_TTL):
        return "uncertain"
    return row["state"]


def history(board, limit=12):
    with ledger.db() as con:
        studio._row(con, board)
        if not features.enabled("gpu_replay", con):
            return []
        rows = con.execute("""select * from gpu_runs where board=? and (? or station not in
                           (select name from gpu_stations where source='noca')) order by created desc, rowid desc limit ?""",
                           (board, features.enabled("desktop_control", con), max(1, min(100, limit))))
        return [dict(row, state=run_state(row)) for row in rows]


def _identity(log):
    if (not isinstance(log, str) or len(log) > 65536 or "ERROR:" in log
            or re.search(r"crashed|llvmpipe|swiftshader|lavapipe|software raster|basic render|\bCPU\b", log, re.I)):
        raise ValueError("missing hardware renderer or failed replay")
    lines = re.findall(r"^Vulkan ([0-9.]+) - Forward\+ - Using Device #[0-9]+: ([ -~]{2,140})$", log, re.M)
    if len(lines) != 1:
        raise ValueError("expected one Vulkan Forward+ hardware device")
    return dict(vulkan=lines[0][0], device=lines[0][1])


def measurement(log):
    device = _identity(log)
    lines = re.findall(r"^PERF_US (.+)$", log, re.M)
    if len(lines) != 1 or "Encoding time:" in log or re.search(r"^FRAME ", log, re.M):
        raise ValueError("run one benchmark without capture or encoding")
    stats = json.loads(lines[0])
    if (not isinstance(stats, dict) or set(stats) != {"p50", "p95", "p99", "samples"}
            or not all(type(v) is int for v in stats.values()) or not 120 <= stats["samples"] <= 10**8
            or not 0 < stats["p50"] <= stats["p95"] <= stats["p99"] <= 60_000_000):
        raise ValueError("invalid frame intervals or too few samples")
    return dict(device, **stats, digest=hashlib.sha256(log.encode()).hexdigest())


def connect(profile):
    """Private owner CLI pipe. No worker management or log import over HTTP or MCP."""
    session = uuid.uuid4().hex
    with ledger.db(write=True) as con:
        d = _station(con, profile["name"])
        if profile != _profile(d):
            raise ValueError("local GPU profile differs from the registered replay")
        if d["session"] and _fresh(d["seen"], HEARTBEAT):
            raise ValueError("GPU workstation already connected")
        run = _active(con, d["name"])
        if run and run["state"] == "running":
            raise ValueError("check interrupted GPU run before reconnecting")
        con.execute("update gpu_stations set session=?,seen=? where name=?", (session, time.time(), d["name"]))
    return session


def disconnect(name, session):
    with ledger.db(write=True) as con:
        con.execute("update gpu_stations set session=null where name=? and session=?", (name, session))


def _allowed(con, d):
    board = studio._row(con, d["board"])
    return (features.enabled("gpu_replay", con)
            and (d["source"] != "noca" or features.enabled("desktop_control", con))
            and d["enabled"] and not coordinator._paused(con)
            and board["state"] not in ("paused", "expired") and d["revision"] == board["head"])


def claim(name, session):
    with ledger.db(write=True) as con:
        _expire(con)
        d = _station(con, name)
        if not session or d["session"] != session:
            raise ValueError("GPU connection changed")
        con.execute("update gpu_stations set seen=? where name=?", (time.time(), name))
        run = _active(con, name)
        if not run or run["state"] != "queued":
            return None
        if (not _allowed(con, d) or registry.station_block(con, d["name"])
                or (run["kind"] == "capture" and not _fresh(d["measured"], MEASUREMENT_TTL))):
            _end(con, run, "cancelled", "grant, pause, benchmark or revision changed")
            return None
        con.execute("update gpu_runs set state='running',started=? where id=?", (time.time(), run["id"]))
        if run["kind"] == "benchmark":
            con.execute("update gpu_stations set measured=null,benchmark=null where name=?", (name,))
        studio.event(con, d["board"], "gpu.started", f"{name} · {run['id']}")
        return dict(id=run["id"], kind=run["kind"])


def _check(con, name, session, rid):
    d = _station(con, name)
    run = _active(con, name)
    if (not session or session != d["session"] or not run or run["id"] != rid or run["state"] != "running"
            or not _fresh(run["started"], RUN_TTL)):
        raise ValueError("GPU run expired or changed")
    return d, run


def failed(name, session, rid):
    with ledger.db(write=True) as con:
        d, run = _check(con, name, session, rid)
        con.execute("update gpu_stations set benchmark=null,measured=null where name=?", (name,))
        _end(con, run, "failed", "inspect local replay log before benchmarking again")


def finish(name, session, rid, report):
    """Only an explicitly concluded run may attach frames or clear its reservation."""
    with ledger.db(write=True) as con:
        d, run = _check(con, name, session, rid)
        p = _profile(d)
        if not _allowed(con, d):
            raise ValueError("dispatch paused or revision changed")
        if report["size"] != [p["width"], p["height"]]:
            raise ValueError("wrong replay resolution")
        log = report["log"]
        if run["kind"] == "benchmark":
            stats = measurement(log)
            con.execute("update gpu_stations set measured=?,seen=?,benchmark=? where name=?",
                        (time.time(), time.time(), json.dumps(stats), name))
            _end(con, run, "completed", f"p95 {stats['p95'] / 1000:g} ms", stats["digest"])
            return stats
        device = _identity(log)
        previous = json.loads(d["benchmark"])
        if any(previous[k] != v for k, v in device.items()):
            raise ValueError("renderer changed since benchmark")
    frames = report["frames"]
    if not isinstance(frames, list) or len(frames) != len(p["cues"]):
        raise ValueError("incomplete GPU capture")
    spec = visual.protocol(p["board"], p["revision"], p["replay"], p["camera"], p["cues"])
    total = 0

    def sample(ms):
        nonlocal total
        f = frames[p["cues"].index(ms)]
        if f["cue"] != ms or not isinstance(f["png"], str):
            raise ValueError("wrong cue")
        raw = base64.b64decode(f["png"], validate=True)
        total += len(raw)
        if (total > MAX_BYTES or list(visual._image(raw).size) != report["size"]
                or f["digest"] != hashlib.sha256(raw).hexdigest()):
            raise ValueError("unexpected GPU frame size or digest")
        if p["source"] == "noca" and f.get("observation") != f["digest"]:
            raise ValueError("missing NOCA observation receipt")
        return raw, ms, None

    def commit(con, sid):
        station, current = _check(con, name, session, rid)
        if not _allowed(con, station):
            raise ValueError("dispatch paused or revision changed")
        con.execute("update gpu_stations set seen=? where name=?", (time.time(), name))
        _end(con, current, "completed", device["device"], sid)

    origin = f"{p['source'].upper()} · {name} · {device['device']} · {rid}"
    return visual.record(spec, origin, sample, commit=commit)
