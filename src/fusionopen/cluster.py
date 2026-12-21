"""Capacity and fairness for local assignments and paired workers sharing inference."""
from __future__ import annotations

import time
from collections import Counter

from . import audit, fleet, ledger


def configure(name, capacity, day, night, *, interactive=1, night_start=22, night_end=7,
              ttl=0, reserved=0):
    """Limits use the coordinator's local time. A zero TTL selects manual capacity."""
    fleet.label(name)
    if not fleet.integer(capacity, 128):
        raise ValueError("capacity must be positive")
    for n in (day, night, reserved):
        fleet.integer(n, capacity)
    fleet.integer(interactive, capacity)
    if fleet.integer(night_start, 23) == fleet.integer(night_end, 23):
        raise ValueError("choose different start and end hours")
    fleet.integer(ttl, 3600)
    with ledger.db(write=True) as db:
        fleet.write_pool(db, name, capacity, reserved)
        db.execute("insert or replace into cluster_limits values (?,?,?,?,?,?,?)",
                   (name, day, night, night_start, night_end, interactive, ttl))
        # Never use an old signal after the owner changes the source or freshness policy.
        db.execute("delete from cluster_reports where name=?", (name,))
        db.execute("delete from inference_signals where pool=?", (name,))
    audit.log("cluster_configured", pool=name, capacity=capacity, day=day, night=night)


def report(name, available, *, observed=None, sample=None):
    """An external ceiling inclusive of our active work. A zero drains the pool."""
    with ledger.db(write=True) as db:
        row = db.execute("""select p.capacity, l.ttl from pools p join cluster_limits l using(name)
                            where name=?""", (name,)).fetchone()
        if not row or not row["ttl"]:
            raise ValueError("configure a cluster with a positive signal TTL first")
        fleet.integer(available, row["capacity"])
        stamp = time.time() if observed is None else observed
        changed = db.execute(
            """insert into cluster_reports values (?,?,?)
               on conflict(name) do update set available=excluded.available, observed=excluded.observed
               where excluded.observed>=cluster_reports.observed""", (name, available, stamp)).rowcount
        if changed:
            if sample is None:
                db.execute("delete from inference_signals where pool=?", (name,))
            else:
                from .telemetry import record
                record(db, name, stamp, row["ttl"], *sample)


def limits(db, now):
    result = {}
    hour = time.localtime(now).tm_hour
    for row in db.execute("""select l.*, r.available, r.observed from cluster_limits l
                              left join cluster_reports r using(name)"""):
        rule = dict(row)
        start, end = rule["night_start"], rule["night_end"]
        night = (start <= hour < end) if start < end else (hour >= start or hour < end)
        rule["period"] = "night" if night else "day"
        ceiling = rule[rule["period"]]
        rule["signal"] = "manual"
        if rule["ttl"]:
            seen = rule["observed"]
            if seen is None or not 0 <= now - seen < rule["ttl"]:
                ceiling = 0
                rule["signal"] = "stale" if seen is not None else "waiting"
            else:
                ceiling = min(ceiling, rule["available"])
                rule["signal"] = "online" if rule["available"] else "draining"
        rule["limit"] = ceiling
        result[rule["name"]] = rule
    return result


def register(db, cfg, rid, plan, lane):
    if lane not in ("interactive", "batch"):
        raise ValueError("choose the interactive or batch lane")
    names = list(plan.workers)
    judge = cfg.judge.get("worker")
    if plan.kind == "code" and plan.pattern in ("cascade", "fanout") and judge in cfg.workers:
        names.append(judge)
    workers = [cfg.workers[n] for n in names]
    if plan.kind in ("ask", "review"):
        protected = [cfg.providers.get(w.provider, {}).get("kind") == "loopback" for w in workers]
        if any(protected) and not all(protected):
            raise ValueError("loopback answers cannot fall back to another provider type")
    # Only a stateless, single API answer may share a worker and bypass checkout locking.
    shared = (len(workers) == 1 and plan.kind in ("ask", "review") and plan.pattern in ("single", "swarm", "visual")
              and workers[0].type == "api" and bool(workers[0].pool))
    db.execute("insert into dispatch(job,lane,shared) values(?,?,?)", (rid, lane, int(shared)))
    needs = Counter()
    for w in workers:
        if w.pool:
            # Reserve the complete route, including concurrent fanout and fallback workers.
            needs[w.pool] += w.units
    for pool, units in needs.items():
        db.execute("insert into allocations values(?,?,?)", (rid, pool, units))


def requests(db):
    needs = {}
    for row in db.execute("""select a.* from jobs j join allocations a on a.job=j.id
                             where j.state='queued'"""):
        needs.setdefault(row["job"], {})[row["pool"]] = row["units"]
    return needs


def blocked(pools, needs, lane):
    for name, units in needs.items():
        p = pools.get(name)
        if not p or "limit" not in p:
            return f"{name} · configure cluster limits"
        if p["signal"] in ("waiting", "stale", "draining"):
            detail = {"waiting": "waiting for a capacity report", "stale": "capacity report expired",
                      "draining": "no new assignments allowed"}
            return f"{name} · {detail[p['signal']]}"
        if units > p["capacity"]:
            return f"{name} · route needs {units}, above total capacity"
        if units > p["free"]:
            return f"{name} · needs {units}, {p['free']} free"
        if lane == "batch" and units > p["batch_free"]:
            return f"{name} · slots held for interactive work"
    return ""


def metrics(db, now=None):
    """Rolling hour of completed coordinator jobs. One verified result per tested winner."""
    now = time.time() if now is None else now
    row = db.execute("""select count(*) completed, count(case when d.verified=1 and r.status in
                    ('ready','merged','checkpoint','discarded','integrated') then 1 end) verified,
                    count(case when r.status='answered' then 1 end) answered,
                    count(case when r.status in ('failed','blocked','held') then 1 end) failed,
                    sum(d.tokens) tokens, coalesce(sum(d.calls),0) measured_calls
                    from runs r join jobs j on j.id=r.id left join dispatch d on d.job=j.id
                    where j.state='done' and r.finished>? and r.finished<=?""", (now - 3600, now)).fetchone()
    return dict(row)


def status():
    with ledger.db() as db:
        return {"pools": fleet.pools(db), "last_hour": metrics(db),
                "queued": [dict(r) for r in db.execute("""select j.project,
                    coalesce(d.lane,'interactive') lane,count(*) jobs from jobs j
                    left join dispatch d on d.job=j.id where j.state='queued' group by j.project,lane""")]}
