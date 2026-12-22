"""Observation-only text inference planning. Never probe, reserve, submit or retry."""
from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import asdict
from decimal import Decimal

from . import cluster, config, fleet, forecast, inference_replay, ledger, loopback, serving, telemetry


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def binding(project):
    return _digest([project.name, str(project.path.resolve())])


def identity(cfg, worker):
    return _digest([asdict(worker), cfg.providers.get(worker.provider)])


def _project(cfg, project):
    if not isinstance(project, str) or project not in cfg.projects:
        raise ValueError("choose a registered project")
    return cfg.projects[project]


def _local(provider):
    if provider.get("kind") != "loopback":
        return False
    try:
        url = loopback.endpoint(provider)
        return url.port != 0
    except (KeyError, AttributeError, TypeError, ValueError):
        return False


def _workers(cfg, project):
    return {name: w for name, w in cfg.enabled_workers(project).items()
            if w.type == "api" and w.model and isinstance(cfg.providers.get(w.provider), dict)
            and type(w.timeout) in (int, float) and 0 < w.timeout < math.inf}


def money(value):
    if type(value) not in (int, float) or not 0 <= value <= 10**6 or not math.isfinite(value):
        raise ValueError("enter a finite non-negative USD amount up to 1,000,000")
    return value


def configure(project, policy="local-only", *, offers=(), budget=0, share=False, **params):
    """Only the owner CLI writes a plan. Approval is for a cost comparison only."""
    cfg = config.load()
    p = _project(cfg, project)
    workers = _workers(cfg, p)
    if policy not in forecast.POLICIES or type(share) is not bool:
        raise ValueError("invalid policy or sharing flag")
    if policy == "local-only" and (offers or budget):
        raise ValueError("local-only plans cannot include cloud options")
    money(budget)
    quotes = {}
    for name, incoming, outgoing in offers:
        worker = workers.get(name)
        if not worker or name in quotes or cfg.providers[worker.provider].get("kind") == "loopback":
            raise ValueError("select distinct, allowed remote API workers")
        if not budget or not money(incoming) or not money(outgoing):
            raise ValueError("a positive USD ceiling and both per-million rates are required")
        quotes[name] = dict(route=identity(cfg, worker), incoming=incoming, outgoing=outgoing)
    settings = dict(policy=policy, budget=budget, quotes=quotes, workload=forecast.workload(**params),
                    shared=[identity(cfg, w) for w in workers.values()] if share else [])
    with ledger.db(write=True) as db:
        db.execute("insert or replace into inference_settings values(?,?,?)",
                   (project, binding(p), json.dumps(settings)))
    return dict(project=project, policy=policy, advisory=True, shared=share, offers=list(quotes))


def save_replay(project, worker, path, slots=128, *, follow=False):
    from . import research_source
    cfg = config.load()
    p = _project(cfg, project)
    w = _workers(cfg, p).get(worker)
    if not w or not w.pool or not _local(cfg.providers[w.provider]):
        raise ValueError("choose an allowed pooled loopback API worker")
    source = research_source.pin(path) if follow else None
    data = inference_replay.read(source[0] if source else path)
    summary = inference_replay.evaluate(data, slots)
    prefix = research_source.prefix(data) if source else None
    scope, route, recorded = binding(p), identity(cfg, w), time.time()
    with ledger.db(write=True) as db:
        research_source.save(db, project, scope, worker, route, summary, recorded)
        db.execute("delete from research_sources where project=?", (project,))
        if source:
            if research_source.pin(source[0]) != source:
                raise ValueError("trace changed during import")
            db.execute("insert into research_sources values(?,?,?,?,?,?,?,?,?,?,?)",
                       (project, scope, worker, route, str(source[0]), slots, len(data), prefix, source[1],
                        "current", recorded))
    return dict(project=project, worker=worker, waves=len(summary["waves"]),
                requests=summary["requests"], answered=summary["answered"], failed=summary["failed"])


def clear(project):
    _project(config.load(), project)
    with ledger.db(write=True) as db:
        db.execute("delete from inference_settings where project=?", (project,))
        db.execute("delete from inference_replays where project=?", (project,))
        db.execute("delete from research_studies where project=?", (project,))
        db.execute("delete from research_sources where project=?", (project,))
    return {"project": project, "policy": "local-only", "shared": False}


def _history(db, scope, route, now, task):
    rows = db.execute("""select a.run_id,a.ok,a.finished-a.started duration,
          u.input_tokens incoming,u.output_tokens outgoing,u.cached_tokens cached,
          coalesce(d.verified=1 and r.winner=a.worker and r.status in
                     ('ready','merged','checkpoint','integrated'),0) verified
        from inference_calls i join attempts a on i.attempt=a.id
        join attempt_usage u on i.attempt=u.attempt join runs r on r.id=a.run_id
        left join dispatch d on d.job=a.run_id
        where i.binding=? and i.route=? and a.finished between ? and ?
        order by i.attempt desc limit 256""", (scope, route, now - 30 * 86400, now)).fetchall()
    return forecast.history(rows, task)


def _price(quote, task):
    # Decimal math prevents a quote rounding below the ceiling at the eligibility check.
    total = (Decimal(str(quote["incoming"])) * task["input_tokens"] +
             Decimal(str(quote["outgoing"])) * task["output_tokens"]) * task["requests"] / 10**6
    return total


def snapshot(db, cfg, project, *, shared=False, policy=None, **params):
    p = _project(cfg, project)
    scope = binding(p)
    row = db.execute("select settings from inference_settings where project=? and binding=?",
                     (project, scope)).fetchone()
    settings = json.loads(row[0]) if row else {}
    if shared and not settings.get("shared"):
        return None
    task = forecast.workload(**(settings.get("workload", {}) | params))
    selected = settings.get("policy", "local-only") if policy is None else policy
    budget = settings.get("budget", 0)
    now = time.time()
    pools = {r["name"]: r for r in fleet.pools(db, now)}
    paused = db.execute("select 1 from kv where k='dispatch_paused' and v='1'").fetchone()
    cooling = {r[0] for r in db.execute("select worker from cooldowns where until>?", (now,))}
    routes, references = [], []
    replay = db.execute("select * from inference_replays where project=? and binding=?", (project, scope)).fetchone()
    archive = None
    for name, w in _workers(cfg, p).items():
        route = identity(cfg, w)
        if shared and route not in settings["shared"]:
            continue
        if task["model"] and w.model != task["model"]:
            continue
        provider = cfg.providers[w.provider]
        local = _local(provider)
        cost = 0
        if not local:
            quote = settings.get("quotes", {}).get(name)
            if (selected == "local-only" or not quote or quote["route"] != route
                    or provider.get("kind") == "loopback"):
                continue
            exact = _price(quote, task)
            cost = float(exact)
            if exact > Decimal(str(budget)):
                continue
            references.append(cost)
        if replay and replay["worker"] == name and replay["route"] == route:
            archive = inference_replay.preview(json.loads(replay["summary"]), shared=shared)
            archive.update(worker=name, recorded=replay["recorded"])
        if w.pool:
            pool = pools.get(w.pool, {"name": w.pool})
            block = cluster.blocked(pools, {w.pool: w.units}, task["lane"])
            metrics = telemetry.read(db, pool, route)
        elif local:
            continue  # No configured physical capacity to reason about.
        else:
            # A remote quote without a pool models one sequential call, never an unlimited fleet.
            pool = dict(signal="quote", free=1, batch_free=1, limit=1)
            block, metrics = "", None
        if paused:
            block = "Coordinator paused"
        elif name in cooling:
            block = "Worker cooling down"
        stats = _history(db, scope, route, now, task)
        deployment = serving.profile(provider) if local else None
        if (deployment and deployment["context"] and not block
                and task["input_tokens"] + task["output_tokens"] > deployment["context"]):
            block = "Request exceeds the declared engine context"
        routes.append(forecast.candidate(task, stats, worker=name, model=w.model, local=local,
                                         pool=pool, units=w.units, metrics=metrics, timeout=w.timeout,
                                         blocked=block, cost=cost) | {"serving": deployment})
    decision = forecast.choose(task, selected, routes, budget)
    avoided = min(references) if references and decision["worker"] and decision["estimated_api_usd"] == 0 else None
    return dict(project=project, as_of=now, **decision, budget_usd=budget, replay=archive,
                avoided_api_usd=avoided, sharing=bool(settings.get("shared")))


def plan(project, **params):
    cfg = config.load()
    with ledger.db() as db:
        db.execute("begin")
        return snapshot(db, cfg, project, **params)


def companion_report(db, project):
    if not db.execute("select 1 from inference_settings where project=?", (project,)).fetchone():
        return None
    return snapshot(db, config.load(), project, shared=True)
