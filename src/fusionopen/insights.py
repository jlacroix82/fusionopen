"""Measured worker calls and owner-defined, project-specific worker presets."""
from __future__ import annotations

import math
import sqlite3
import time
import uuid
from collections import defaultdict

from . import config, coordinator, director, ledger
from .orchestrator import Plan


def _stats(rows, hours):
    def measured(field):
        values = [r[field] for r in rows if r[field] is not None]
        return sum(values) if values else None

    def ratio(n, d):
        return round(n / d, 2) if d and n is not None else None

    times = sorted(r["ms"] for r in rows)
    covered = [r for r in rows if r["cached"] is not None]
    timed = [r for r in rows if r["outgoing"] is not None and r["ms"] > 0]
    merged = {r["run_id"] for r in rows if r["status"] == "merged" and r["winner"] == r["worker"]}
    integrated = {r["run_id"] for r in rows if r["status"] == "integrated" and r["winner"] == r["worker"]}
    verified = {r["run_id"] for r in rows if r["verified"] and r["winner"] == r["worker"]
                and r["status"] in ("ready", "merged", "checkpoint", "integrated")}
    reports = sum(r["total"] is not None for r in rows)
    return dict(calls=len(rows), successes=sum(r["ok"] for r in rows),
                limited=sum(r["rate_limited"] for r in rows),
                first_call_successes=sum(r["first_call"] and r["ok"] for r in rows),
                first_calls=sum(r["first_call"] for r in rows),
                input_tokens=measured("incoming"), output_tokens=measured("outgoing"),
                cached_tokens=measured("cached"), total_tokens=measured("total"), reports=reports,
                cache_percent=ratio(100 * sum(r["cached"] for r in covered), sum(r["incoming"] for r in covered)),
                output_per_second=ratio(sum(r["outgoing"] for r in timed) * 1000, sum(r["ms"] for r in timed)),
                p95_ms=round(times[math.ceil(.95 * len(times)) - 1]) if times else None,
                merged=len(merged), integrations_reviewed=len(integrated),
                verified=len(verified), verified_per_hour=round(len(verified) / hours, 3),
                tokens_per_merge=ratio(measured("total"), len(merged)) if len(rows) == reports else None)


def usage(db, project, hours=24):
    """Group by the route recorded at call time. Never re-label old calls using today's config."""
    if type(hours) is not int or not 1 <= hours <= 24 * 30:
        raise ValueError("choose 1 to 720 hours")
    end = time.time()
    rows = db.execute("""select a.worker,a.run_id,a.ok,a.rate_limited,r.status,r.winner,u.model,u.provider,
            max(0,(a.finished-a.started)*1000) ms,
            d.verified,a.id=(select b.id from attempts b where b.run_id=a.run_id
                              order by b.started,b.id limit 1) first_call,
            coalesce(u.input_tokens,m.input_tokens) incoming,coalesce(u.output_tokens,m.output_tokens) outgoing,
            coalesce(u.cached_tokens,m.cached_tokens) cached,coalesce(u.total_tokens,m.input_tokens+m.output_tokens) total
        from attempts a join runs r on r.id=a.run_id
        left join dispatch d on d.job=r.id
        left join attempt_usage u on a.id=u.attempt
        left join studio_meter m on m.job=a.run_id and u.attempt is null
            and not exists(select 1 from attempts b where b.run_id=a.run_id and b.id!=a.id)
        where r.project=? and a.finished between ? and ? order by a.finished""",
        (project, end - 3600 * hours, end)).fetchall()
    groups = defaultdict(list)
    for r in rows:
        groups[(r["worker"], r["provider"], r["model"])].append(r)
    routes = [dict(worker=w, provider=p, model=m, **_stats(group, hours)) for (w, p, m), group in groups.items()]
    return dict(project=project, hours=hours, through=end, totals=_stats(rows, hours),
                routes=sorted(routes, key=lambda r: (-r["calls"], r["worker"])))


def report(project, hours=24):
    if project not in config.load_projects():
        raise ValueError("unknown project")
    with ledger.db() as db:
        return usage(db, project, hours)


def _text(value, limit):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or "\0" in value:
        raise ValueError(f"provide 1 to {limit} characters")
    return value.strip()


def _route(cfg, project, worker, kind):
    p = cfg.projects.get(project)
    if not p or kind not in ("ask", "code"):
        raise ValueError("choose a registered project and an advice or code profile")
    scope = coordinator.fingerprint(cfg, p, [worker])
    w = cfg.workers[worker]
    if kind == "ask" and not director.eligible(w):
        raise ValueError("advice requires an API worker or an explicit read-only CLI command")
    if kind == "code" and (w.type != "cli" or p.isolation != "worktree"):
        raise ValueError("editing requires a CLI worker and Git worktree isolation")
    return p, scope


def create(project, name, worker, kind, instructions):
    _, scope = _route(config.load(), project, worker, kind)
    sid = "specialist-" + uuid.uuid4().hex[:16]
    try:
        with ledger.db(write=True) as db:
            db.execute("insert into specialists values(?,?,?,?,?,?,?)",
                       (sid, project, _text(name, 64), worker, kind, _text(instructions, 2000), scope))
    except sqlite3.IntegrityError as exc:
        raise ValueError("choose a distinct specialist name in this project") from exc
    return {"id": sid}


def listing(project):
    cfg = config.load()
    with ledger.db() as db:
        profiles = [dict(r) for r in db.execute("select * from specialists where project=? order by name", (project,))]
    for s in profiles:
        original = s.pop("scope")
        try:
            _, current = _route(cfg, project, s["worker"], s["kind"])
            s["available"] = original == current and not ledger.cooling(s["worker"])
        except ValueError:
            s["available"] = False
    return profiles


def remove(project, profile):
    with ledger.db(write=True) as db:
        if not db.execute("delete from specialists where id=? and project=?", (profile, project)).rowcount:
            raise ValueError("unknown specialist")
    return {"removed": True}


def queue(project, profile, task, key, lane="interactive"):
    """No model planner, free-form route overrides, implicit fallbacks or capacity bypass."""
    with ledger.db() as db:
        s = db.execute("select * from specialists where project=? and id=?", (project, profile)).fetchone()
    if not s:
        raise ValueError("unknown specialist")
    cfg = config.load()
    p, scope = _route(cfg, project, s["worker"], s["kind"])
    if scope != s["scope"] or ledger.cooling(s["worker"]):
        raise ValueError("worker cooling or route changed, review the worker before submitting")
    plan = Plan(s["kind"], "single", [s["worker"]], p.effort or cfg.default_effort, "specialist", s["name"])
    prompt = s["instructions"] + "\n\nTask\n" + _text(task, 8000)
    rid = coordinator.submit(cfg, plan, p, prompt, key=profile + "/" + _text(key, 120), lane=lane)
    return {"id": rid}


def commands(sub):
    cmd = sub.add_parser("insights", help="show measured calls for a project")
    cmd.add_argument("project")
    cmd.add_argument("--hours", type=int, default=24)
    cmd.set_defaults(fn=lambda a: print(ledger.dumps(report(a.project, a.hours))))
    ops = sub.add_parser("specialist", help="manage pinned project workers").add_subparsers(required=True)
    for name, method, fields in (("list", listing, ()), ("add", create, ("name", "worker", "kind", "instructions")),
                                 ("remove", remove, ("profile",)), ("queue", queue, ("profile", "task"))):
        cmd = ops.add_parser(name)
        cmd.add_argument("project")
        for field in fields:
            cmd.add_argument(field)
        if name == "queue":
            cmd.add_argument("--key", required=True)
            cmd.add_argument("--lane", choices=["interactive", "batch"], default="interactive")
            fields += ("key", "lane")
        cmd.set_defaults(fn=lambda a, f=method, fields=fields: print(
            ledger.dumps(f(a.project, *(getattr(a, k) for k in fields)))))
