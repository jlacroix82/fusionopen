"""Owner catalog and restrictive scheduling rules. Identities never come from names."""
from __future__ import annotations

import json
import re
import time
import uuid

from . import features as switches, ledger, onboarding

ROLES = ("compute", "sense", "act", "store", "interface")
KINDS = ("computer", "server", "accelerator", "phone", "tablet", "sbc", "microcontroller",
         "sensor", "appliance", "gateway", "storage", "wearable", "other")
HOME_KINDS = ("sensor", "appliance", "microcontroller", "wearable")
HOME_ROLES = ("sense", "act")


def choices(db=None):
    if switches.enabled("home_devices", db):
        return ROLES, KINDS
    return tuple(r for r in ROLES if r not in HOME_ROLES), tuple(k for k in KINDS if k not in HOME_KINDS)


NETWORKS = ("wired", "wifi", "cellular", "offline")
TTL = 90
DEFAULT_ROLES = '["compute"]'


def _text(value, limit, required=False):
    if (not isinstance(value, str) or len(value) > limit or (required and not value.strip())
            or any(not ch.isprintable() for ch in value)):
        raise ValueError(f"expected a single line up to {limit} characters")
    return value.strip()


def _validate(values, *, policy=False):
    fields = {"battery": (0, 100), "cpu": (0, 100), "temperature": (-50, 150)}
    if not isinstance(values, dict) or values.keys() - fields.keys() - {"power", "network"}:
        raise ValueError("invalid device conditions")
    for key, value in values.items():
        if key in fields:
            lo, hi = fields[key]
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError(f"{key} must be an integer between {lo} and {hi}")
        elif key == "network":
            if value not in (NETWORKS[:-1] if policy else NETWORKS):
                raise ValueError("invalid network type")
        elif value not in (("plugged",) if policy else ("plugged", "battery")):
            raise ValueError("invalid power source")
    return values


def _current(db, did):
    if not isinstance(did, str) or not re.fullmatch(r"(?:device|node)-[a-f0-9]{16}", did):
        raise ValueError("invalid registry ID")
    row = db.execute("select * from device_registry where id=?", (did,)).fetchone()
    peer = db.execute("select name from devices where id=? and state='approved'", (did,)).fetchone()
    if not peer and (not row or not did.startswith("node-")):
        raise ValueError("unknown or unapproved device")
    if row and (row["kind"] in HOME_KINDS or set(json.loads(row["roles"])).intersection(HOME_ROLES)):
        switches.require("home_devices", db)
    return peer, row["revision"] if row else 0


def save(name, kind, roles, *, location="", features=None, notes="", access="mapped", limits=None,
         id=None, revision=0):
    """Replace a complete owner profile. Never create or change a grant."""
    name = _text(name, 80, True)
    location, notes = _text(location, 100), _text(notes, 300)
    if kind not in KINDS or not isinstance(roles, list) or not 1 <= len(roles) <= len(ROLES) or any(
            role not in ROLES for role in roles) or len(set(roles)) != len(roles):
        raise ValueError("choose a device type and one or more distinct roles")
    features = [] if features is None else features
    if not isinstance(features, list) or len(features) > 16 or any(
            not isinstance(k, str) or not re.fullmatch("[a-z][a-z0-9_-]{0,39}", k) for k in features):
        raise ValueError("use up to 16 simple capability tags, e.g. motion or speech-to-text")
    limits = _validate({} if limits is None else limits, policy=True)
    with ledger.db(write=True) as db:
        if kind in HOME_KINDS or set(roles).intersection(HOME_ROLES):
            switches.require("home_devices", db)
        peer, current = _current(db, id) if id is not None else (None, 0)
        if type(revision) is not int or revision != current:
            raise ValueError("device changed, reload before editing")
        if peer:
            if name != peer["name"] or access not in ("approved", "probe", "paused"):
                raise ValueError("keep the paired name and choose a dispatch policy")
        elif access != "mapped":
            raise ValueError("unpaired devices are map only")
        did = id or "node-" + uuid.uuid4().hex[:16]
        db.execute("""insert into device_registry values(?,?,?,?,?,?,?,?,?,?)
                      on conflict(id) do update set revision=excluded.revision, name=excluded.name,
                      kind=excluded.kind, roles=excluded.roles, location=excluded.location,
                      features=excluded.features, notes=excluded.notes, access=excluded.access,
                      limits=excluded.limits""",
                   (did, current + 1, name, kind, json.dumps(roles), location, json.dumps(sorted(set(features))),
                    notes, access, json.dumps(limits)))
    return dict(id=did, revision=current + 1)


def remove(id, revision):
    with ledger.db(write=True) as db:
        peer, current = _current(db, id)
        if peer:
            raise ValueError("pause or revoke a paired worker instead")
        if type(revision) is not int or current != revision:
            raise ValueError("device changed, reload before removing")
        forget(db, id)
    return {"removed": id}


def forget(db, did):
    db.execute("delete from device_signals where device=?", (did,))
    db.execute("delete from device_registry where id=?", (did,))


def record(db, did, sample, source):
    # A snapshot replaces every field. Old readings must never inherit a new timestamp.
    _validate(sample)
    now = time.time()
    db.execute("insert or replace into device_signals values(?,?,?,?)",
               (did, now, source, json.dumps(sample)))
    return dict(id=did, received=now)


def observe(id, sample):
    with ledger.db(write=True) as db:
        _current(db, id)
        return record(db, id, sample, "owner")


def _signal(row):
    if not row or row["received"] is None:
        return None
    return dict(source=row["source"], received=row["received"], sample=json.loads(row["sample"]),
                fresh=0 <= time.time() - row["received"] < TTL)


def _reason(access, roles, limits, signal, capability):
    if access == "mapped":
        return "map only"
    if access == "paused" or "compute" not in roles:
        return "device paused" if access == "paused" else "compute role disabled"
    if access == "probe" and capability != "probe":
        return "probe only"
    fresh = signal and signal["fresh"]
    if limits and not fresh:
        return "fresh status required"
    sample = signal["sample"] if fresh else {}
    if sample.get("network") == "offline":
        return "reported offline"
    for key, threshold in limits.items():
        if key not in sample:
            return f"{key} unknown"
        value = sample[key]
        if key in ("network", "power"):
            if value != threshold:
                return f"requires {threshold}"
        elif key == "battery" and value < threshold:
            return "battery too low"
        elif key != "battery" and value > threshold:
            return f"{key} too high"
    return ""


def block(db, did, capability):
    row = db.execute("""select r.roles,r.access,r.limits,s.* from devices d
                        left join device_registry r on r.id=d.id left join device_signals s on s.device=d.id
                        where d.id=? and d.state='approved'""", (did,)).fetchone()
    if not row:
        return "not approved"
    return _reason(row["access"] or "approved", json.loads(row["roles"] or DEFAULT_ROLES),
                   json.loads(row["limits"] or "{}"), _signal(row), capability)


def station_block(db, station):
    link = db.execute("select device from hardware_profiles where station=?", (station,)).fetchone()
    return block(db, link["device"], "gpu") if link else ""


# Approved peers have a virtual default profile on upgrade. No writes or name matching.
_CATALOG = """
with catalog as (
 select d.id,d.name,d.project,d.capabilities,d.last_seen,
        coalesce(r.revision,0) revision,coalesce(r.kind,'computer') kind,
        coalesce(r.roles,?) roles,coalesce(r.location,'') location,
        coalesce(r.features,'[]') features,coalesce(r.notes,'') notes,
        coalesce(r.access,'approved') access,coalesce(r.limits,'{}') limits
 from devices d left join device_registry r on r.id=d.id where d.state='approved'
 union all
 select id,name,null,'[]',null,revision,kind,roles,location,features,notes,access,limits
 from device_registry where access='mapped'
)
select c.*,s.received,s.source,s.sample,h.station,h.data is not null as hardware_shared,
       e.sleeping,e.next_wake,e.benchmark,e.measured
from catalog c left join device_signals s on s.device=c.id left join hardware_profiles h on h.device=c.id
left join edge_profiles e on e.device=c.id
where (?='' or instr(c.roles,?)>0) and (?='' or c.kind=?)
and (?='' or instr(lower(c.name||' '||c.location||' '||c.kind||' '||c.roles||' '||c.features||' '||
    coalesce(c.project,'')||' '||c.capabilities||' '||c.id),lower(?))>0)
"""


def _entry(row):
    from .team import LEASE_SECONDS
    entry = dict(row)
    entry["signal"] = _signal(row)
    entry["edge"] = onboarding.summary(row)
    for key in ("source", "received", "sample", "sleeping", "next_wake", "benchmark", "measured"):
        del entry[key]
    for key in ("roles", "features", "capabilities", "limits"):
        entry[key] = json.loads(entry[key])
    entry["paired"] = row["project"] is not None
    entry["hardware_shared"] = bool(row["hardware_shared"])
    entry["online"] = (not row["sleeping"] and row["last_seen"] is not None
                       and 0 <= time.time() - row["last_seen"] < LEASE_SECONDS)
    entry["restriction"] = _reason(row["access"], entry["roles"], entry["limits"], entry["signal"],
                                   "probe" if row["access"] == "probe" else "work")
    return entry


def listing(role="", kind="", offset=0, limit=12, query=""):
    if (role not in ("", *ROLES) or kind not in ("", *KINDS) or type(offset) is not int
            or not 0 <= offset <= 2**31 - 1 or type(limit) is not int or not 1 <= limit <= 50):
        raise ValueError("choose a valid role, type, offset and 1–50 devices")
    query = _text(query, 100)
    params = (DEFAULT_ROLES, role, json.dumps(role), kind, kind, query, query)
    with ledger.db() as db:
        db.execute("begin")
        roles, kinds = choices(db)
        if (role and role not in roles) or (kind and kind not in kinds):
            switches.require("home_devices", db)
        catalog = _CATALOG
        if roles != ROLES:
            catalog += """ and c.kind not in (select value from json_each(?))
                and not exists (select 1 from json_each(c.roles) where value in (select value from json_each(?)))"""
            params += (json.dumps(HOME_KINDS), json.dumps(HOME_ROLES))
        total = db.execute("select count(*) from (" + catalog + ")", params).fetchone()[0]
        page = db.execute(catalog + " order by c.name collate nocase,c.id limit ? offset ?",
                          (*params, limit, offset))
        entries = [_entry(row) for row in page]
    return dict(devices=entries, total=total, offset=offset, next=offset + limit if offset + limit < total else None,
                roles=roles, kinds=kinds, status_ttl=TTL)


def public_page(role, kind, offset, limit):
    # No free-text search here. Even a hit count could disclose private locations.
    page = listing(role, kind, offset, limit)
    fields = ("id", "name", "kind", "roles", "features", "paired", "project", "capabilities",
              "access", "restriction", "online", "hardware_shared", "edge")
    devices = [{key: d[key] for key in fields} for d in page["devices"]]
    return page | dict(devices=devices, advisory=True)


def commands(sub):
    parser = sub.add_parser("registry", help="map devices and restrict approved workers")
    actions = parser.add_subparsers(dest="action", required=True)

    def command(name, handler, help_text):
        p = actions.add_parser(name, help=help_text)
        p.set_defaults(fn=lambda args: print(ledger.dumps(handler(args))))
        return p

    p = command("list", lambda a: listing(a.role, a.kind, a.offset, a.limit, a.query), "search the catalog")
    p.add_argument("--role", choices=ROLES, default="")
    p.add_argument("--kind", choices=KINDS, default="")
    p.add_argument("--query", default="")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=12)
    p = command("save", lambda a: save(a.name, a.kind, a.role, location=a.location, features=a.feature,
                                       notes=a.notes, access=a.access, limits=json.loads(a.limits),
                                       id=a.id, revision=a.revision), "add or replace one complete profile")
    p.add_argument("name")
    p.add_argument("--kind", choices=KINDS, required=True)
    p.add_argument("--role", choices=ROLES, action="append", required=True)
    p.add_argument("--feature", action="append")
    p.add_argument("--location", default="")
    p.add_argument("--notes", default="")
    p.add_argument("--access", choices=("mapped", "approved", "probe", "paused"), default="mapped")
    p.add_argument("--limits", default="{}", help="JSON availability rules")
    p.add_argument("--id")
    p.add_argument("--revision", type=int, default=0)
    p = command("observe", lambda a: observe(a.id, json.loads(a.sample)), "replace the latest status snapshot")
    p.add_argument("id")
    p.add_argument("sample", help="JSON status object")
    p = command("remove", lambda a: remove(a.id, a.revision), "remove a map-only device")
    p.add_argument("id")
    p.add_argument("--revision", type=int, required=True)
