"""Owner-granted workstations with project scope and exclusive, expiring Studio reservations."""
from __future__ import annotations

from pathlib import Path
import json
import re
import time
import uuid

from . import features
from . import config, coordinator, ledger, noca, studio


def import_profile(name):
    """Register an observation-only controller from a locally provisioned directory."""
    features.require("desktop_control")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise ValueError("enter a local profile name")
    root = config.home() / "controllers"
    path = root / name
    file = path / "controller.json"
    if (root.is_symlink() or path.is_symlink() or file.is_symlink() or not file.is_file()
            or file.stat().st_size > 4096):
        raise ValueError("install a controller profile in the coordinator home first")
    profile = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(profile, dict) or set(profile) != {"project", "endpoint"}:
        raise ValueError("expected a project and endpoint in controller.json")
    return register(name, profile["project"], profile["endpoint"], path / "ca.pem", path / "token")


def register(name, project, url, ca, token_file, button=None, reference=None):
    """Only the local CLI may grant controller access. Never store the token itself."""
    features.require("desktop_control")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name) or project not in config.load_projects():
        raise ValueError("choose a short workstation name and registered project")
    if (button is None) != (reference is None):
        raise ValueError("a replay button requires coordinates and an approved PNG")
    pin = None
    if button is not None:
        with Path(reference).open("rb") as f:
            pin = json.dumps(noca.button_pin(f.read(noca.MAX_IMAGE + 1), *button))
    address = noca.endpoint(url)
    ca, token_file = (str(Path(f).expanduser().absolute()) for f in (ca, token_file))
    noca.credentials(ca, token_file)
    with ledger.db(write=True) as con:
        features.require("desktop_control", con)
        if (con.execute("select 1 from desktops where name=? collate nocase or endpoint=?", (name, address)).fetchone()
                or con.execute("select 1 from gpu_stations where name=?", (name,)).fetchone()):
            raise ValueError("workstation name or controller already registered")
        con.execute("insert into desktops(name,project,endpoint,ca,token_file,button) values(?,?,?,?,?,?)",
                    (name, project, address, ca, token_file, pin))
    return name


def _get(con, name):
    row = con.execute("select * from desktops where name=?", (name,)).fetchone()
    if not row:
        raise ValueError("unknown desktop")
    return dict(row)


def _state(d):
    live = (d["expires"] or 0) > time.time()
    if d["busy"]:
        return "capturing" if live else "uncertain"
    if not d["enabled"]:
        return "disabled"
    return "reserved" if live else "available"


def listing():
    with ledger.db() as con:
        if not features.enabled("desktop_control", con):
            return []
        rows = con.execute("select name, project, button, enabled, board, lease, expires, busy, last_seen "
                           "from desktops order by name")
        result = []
        for row in rows:
            state = _state(row)
            public = {k: row[k] for k in ("name", "project", "last_seen")}
            public["trigger"] = bool(row["button"])
            if state in ("reserved", "capturing", "uncertain"):
                public.update({k: row[k] for k in ("board", "lease", "expires")})
            result.append(dict(public, state=state))
        return result


def manage(name, action):
    with ledger.db(write=True) as con:
        if action == "enable":
            features.require("desktop_control", con)
        d = _get(con, name)
        if _state(d) not in ("available", "disabled"):
            raise ValueError("release the reservation first")
        if action == "forget":
            con.execute("delete from desktops where name=?", (name,))
        elif action in ("enable", "disable"):
            con.execute("update desktops set enabled=? where name=?", (int(action == "enable"), name))
        else:
            raise ValueError("unknown workstation action")


def reserve(name, board, minutes=10):
    if type(minutes) is not int or not 1 <= minutes <= 60:
        raise ValueError("reserve for 1–60 minutes")
    lease = "lease-" + uuid.uuid4().hex[:16]
    with ledger.db(write=True) as con:
        features.require("desktop_control", con)
        d = _get(con, name)
        b = studio._row(con, board)
        if d["project"] != b["project"] or _state(d) != "available" or coordinator._paused(con):
            raise ValueError("desktop unavailable, wrong project or dispatch paused")
        until = time.time() + minutes * 60
        con.execute("update desktops set board=?,lease=?,expires=? where name=?", (board, lease, until, name))
        studio.event(con, board, "desktop.reserved", f"{name} · {minutes} min")
    return dict(name=name, board=board, lease=lease, expires=until)


def release(name, lease, *, recovered=False):
    with ledger.db(write=True) as con:
        d = _get(con, name)
        if not lease or lease != d["lease"] or (d["busy"] and not (recovered and _state(d) == "uncertain")):
            raise ValueError("reservation changed or capture still active")
        con.execute("update desktops set board=null,lease=null,expires=null,busy=null where name=?", (name,))
        studio.event(con, d["board"], "desktop.recovered" if recovered else "desktop.released", name)


def _check(con, name, lease, board, busy=None, needed=0):
    features.require("desktop_control", con)
    d = _get(con, name)
    if (not lease or d["lease"] != lease or d["board"] != board or d["busy"] != busy
            or not d["enabled"] or time.time() + needed >= d["expires"] or coordinator._paused(con)):
        raise ValueError("desktop busy, paused or reservation changed or too short")
    return d


def capture(name, lease, board, revision, replay, camera, cues, trigger=False):
    from . import visual
    spec = visual.protocol(board, revision, replay, camera, cues)
    if type(trigger) is not bool:
        raise ValueError("trigger must be a boolean")
    ticket = uuid.uuid4().hex
    with ledger.db(write=True) as con:
        profile = _check(con, name, lease, board, needed=cues[-1] / 1000 + 1)
        if trigger and not profile["button"]:
            raise ValueError("desktop is observation only")
        con.execute("update desktops set busy=? where name=?", (ticket, name))
        mode = "replay button" if trigger else "observe"
        studio.event(con, board, "desktop.started", f"{name} · {mode} · {len(cues)} frames")
    try:
        source = noca.Computer(profile)
        if trigger:
            with ledger.db() as con:
                _check(con, name, lease, board, ticket)
            source.trigger()
        start = time.monotonic()

        def sample(ms):
            time.sleep(max(0, ms / 1000 - (time.monotonic() - start)))
            with ledger.db() as con:
                _check(con, name, lease, board, ticket)
            observed = round((time.monotonic() - start) * 1000)
            raw, _ = source.screenshot()
            return raw, observed, round((time.monotonic() - start) * 1000) - observed

        def finish(con):
            _check(con, name, lease, board, ticket)
            con.execute("update desktops set busy=null,last_seen=? where name=?", (time.time(), name))

        return visual.record(spec, f"NOCA {name} · {mode}", sample, finish)
    except BaseException:
        with ledger.db(write=True) as con:
            if con.execute("update desktops set busy=null where name=? and busy=?", (name, ticket)).rowcount:
                studio.event(con, board, "desktop.failed", name + " · inspect target before retrying")
        raise
