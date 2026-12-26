"""Local owner switches for optional integrations, shared by all processes in one home."""
from __future__ import annotations

from . import ledger

OPTIONS = {
    "home_devices": ("Home device inventory", "Map appliances, sensors and sensing or actuation roles. Inventory only."),
    "desktop_control": ("NOCA desktop control", "Register desktops, capture screens and use approved replay buttons."),
    "gpu_replay": ("GPU replay", "Schedule pinned graphics benchmarks and captures. NOCA requires both switches."),
    "visual_qa": ("Studio visual QA", "Sample clips, compare frames and request visual reviews of captures."),
    "game_evidence": ("Godot race evidence", "Import and evaluate race telemetry. Portable evidence remains available."),
    "media_sharing": ("Companion media", "Publish private clips and stills, play them and mark frames on Companion."),
}


def enabled(name, db=None):
    if name not in OPTIONS:
        raise ValueError("unknown optional feature")
    if db is None:
        with ledger.db() as con:
            return enabled(name, con)
    row = db.execute("select v from kv where k=?", ("feature." + name,)).fetchone()
    return bool(row and row[0] == "on")


def require(name, db=None):
    if not enabled(name, db):
        raise ValueError(f"{OPTIONS[name][0]} is off. Enable it in Settings or run fo features enable {name}")


def report():
    with ledger.db() as db:
        db.execute("begin")
        return {k: dict(enabled=enabled(k, db), title=v[0], description=v[1]) for k, v in OPTIONS.items()}


def change(name, enabled):
    if not isinstance(name, str) or name not in OPTIONS or type(enabled) is not bool:
        raise ValueError("choose an optional feature and a boolean")
    with ledger.db(write=True) as db:
        if not enabled and name in ("desktop_control", "gpu_replay"):
            from . import gpu
            if name == "desktop_control" and db.execute("select 1 from desktops where busy is not null").fetchone():
                raise ValueError("finish or recover the active desktop capture first")
            rows = db.execute("""select r.* from gpu_runs r join gpu_stations s on r.station=s.name
                where r.state in ('running','queued') and (? or s.source='noca')""",
                              (name == "gpu_replay",)).fetchall()
            if any(r["state"] == "running" for r in rows):
                raise ValueError("finish or recover the active replay first")
            for row in rows:
                gpu._end(db, row, "cancelled", "Optional feature disabled")
        if not enabled and name == "visual_qa":
            if db.execute("""select 1 from visual_reviews v join jobs j on j.id=v.job
                             where j.state in ('running','uncertain','deciding')""").fetchone():
                raise ValueError("finish or recover the active visual review first")
            db.execute("""update jobs set state='cancelled',note='Visual QA disabled'
                       where state='queued' and id in (select job from visual_reviews)""")
        db.execute("insert or replace into kv values (?,?)", ("feature." + name, "on" if enabled else "off"))
    return report()


def commands(sub):
    group = sub.add_parser("features", help="owner settings for optional integrations")
    actions = group.add_subparsers(dest="operation", required=True)
    actions.add_parser("list").set_defaults(fn=lambda a: print(ledger.dumps(report())))
    for action in ("enable", "disable"):
        p = actions.add_parser(action)
        p.add_argument("name", choices=OPTIONS)
        p.set_defaults(fn=lambda a: print(ledger.dumps(change(a.name, a.operation == "enable"))))
