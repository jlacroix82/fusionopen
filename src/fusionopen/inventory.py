"""User-described topology. Mapping a resource never grants an execution permission."""
from __future__ import annotations

import json
import uuid

from . import ledger

ROLES = ("compute", "inference", "storage", "control", "pool", "review", "account")


def listing():
    with ledger.db() as con:
        return [dict(r) | {"roles": json.loads(r["roles"])}
                for r in con.execute("select * from resources order by name")]


def save(name, roles, notes="", parent=None, id=None):
    name = name.strip()
    if not name or len(name) > 100 or len(notes) > 500:
        raise ValueError("enter a short resource name and up to 500 characters of notes")
    if not isinstance(roles, list) or not roles or not set(roles) <= set(ROLES):
        raise ValueError("select one or more capabilities")
    with ledger.db(write=True) as con:
        parents = dict(con.execute("select id,parent from resources"))
        if id and id not in parents:
            raise ValueError("unknown resource")
        rid = id or uuid.uuid4().hex[:12]
        if con.execute("select 1 from resources where name=? and id<>?", (name, rid)).fetchone():
            raise ValueError("name already mapped, edit the existing resource")
        current = parent
        while current:
            if current == rid or current not in parents:
                raise ValueError("invalid group or circular link")
            current = parents[current]
        con.execute("""insert into resources(id,name,roles,parent,notes) values (?,?,?,?,?)
                     on conflict(id) do update set name=excluded.name,roles=excluded.roles,
                     parent=excluded.parent,notes=excluded.notes""",
                    (rid, name, json.dumps(sorted(set(roles))), parent or None, notes.strip()))
    return rid


def remove(rid):
    with ledger.db(write=True) as con:
        con.execute("update resources set parent=null where parent=?", (rid,))
        con.execute("delete from resources where id=?", (rid,))
