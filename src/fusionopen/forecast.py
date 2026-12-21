"""Pure advisory model. No queue, provider clients or credentials."""
from __future__ import annotations

import math

from . import fleet
from .inference_replay import percentile

POLICIES = ("local-only", "local-preferred", "performance", "economy")
MIN_SAMPLES = 5


def workload(lane="batch", requests=1, input_tokens=1024, output_tokens=256, deadline=120, model="", prefix_tokens=0):
    if lane not in ("interactive", "batch"):
        raise ValueError("choose interactive or batch")
    for n, maximum in ((requests, 4096), (input_tokens, 10**7), (output_tokens, 10**7), (deadline, 86400)):
        if not fleet.integer(n, maximum):
            raise ValueError("request counts, tokens and deadlines must be positive")
    fleet.integer(prefix_tokens, input_tokens)
    if model != "":
        fleet.label(model, fleet.MODEL)
    return dict(lane=lane, requests=requests, input_tokens=input_tokens,
                output_tokens=output_tokens, deadline=deadline, model=model, prefix_tokens=prefix_tokens)


def history(rows, task):
    """Compare requests of similar input and output sizes on this exact route."""
    similar, hits = [], []
    verified = set()
    failures = 0
    for r in rows:
        if not r["ok"]:
            # Failed calls often have no token report. Retain them in the safety signal.
            failures += 1
            continue
        if r["verified"]:
            verified.add(r["run_id"])
        if (r["duration"] > 0 and r["incoming"] and r["outgoing"]
                and .5 <= r["incoming"] / task["input_tokens"] <= 2
                and .5 <= r["outgoing"] / task["output_tokens"] <= 2):
            similar.append(r["duration"])
            if "cached" in r.keys() and r["cached"] is not None and 0 <= r["cached"] <= r["incoming"]:
                hits.append(r["cached"] / r["incoming"])
    p90 = percentile(similar, .9) if len(similar) >= MIN_SAMPLES else None
    ratio = round(100 * sum(hits) / len(hits), 2) if len(hits) >= MIN_SAMPLES else None
    return dict(cached_pct=ratio, cache_samples=len(hits), calls=len(rows), failures=failures, verified=len(verified), matches=len(similar),
                p90_s=round(p90, 3) if p90 is not None else None)


def candidate(task, stats, *, worker, model, local, pool, units, metrics, timeout, blocked="", cost=0):
    """Give a per-wave bound. A recommendation never grants capacity."""
    lane = task["lane"]
    requested = task["requests"]
    free = pool.get("batch_free" if lane == "batch" else "free", 0)
    limit = min(requested, free // units)
    reasons = []
    if blocked:
        limit = 0
        reasons.append(blocked)
    if not limit and not blocked:
        reasons.append("No capacity in this lane")
    if metrics and (metrics.get("waiting") or (metrics.get("cache_pct") or 0) >= 95):
        limit = 0
        reasons.append("Engine queue or KV cache pressure")
    p90 = stats["p90_s"]
    if stats["calls"] >= MIN_SAMPLES and stats["failures"] * 5 >= stats["calls"]:
        limit = min(limit, 1)
        reasons.append("At least one in five recent calls failed")
    if p90 is None:
        limit = min(limit, 1) if local else 0
        reasons.append("Five comparable successes are needed to estimate elapsed time")
    elif p90 >= timeout or p90 > task["deadline"]:
        limit = 0
        reasons.append("One call risks exceeding the timeout or deadline")
    elif p90 >= timeout * .8 or (metrics and (metrics.get("cache_pct") or 0) >= 85):
        limit = min(limit, max(1, limit // 2))
        reasons.append("Reduced concurrency near timeout or cache limit")
    if limit and limit < requested and p90 is not None:
        reasons.append(f"{limit} of {requested} requests fit the next wave")
    if not reasons:
        reasons.append("Fits available capacity and measured call budget")
    waves = math.ceil(requested / limit) if limit and p90 is not None else None
    estimate = round(waves * p90, 3) if waves and p90 is not None else None
    meets = estimate <= task["deadline"] if estimate is not None else None
    if meets is False:
        reasons.append("Full batch may miss the deadline")
    return dict(worker=worker, model=model, local=local, pool=pool.get("name"), units=units,
                signal=pool.get("signal", "unconfigured"), capacity=pool.get("capacity"),
                free=free, used=pool.get("used"), ceiling=pool.get("limit"),
                observed=pool.get("observed"), metrics=metrics, stats=stats, reasons=reasons,
                wave=limit, waves=waves, estimate_s=estimate, meets_deadline=meets, cost_usd=cost)


def choose(task, policy, routes, budget):
    if policy not in POLICIES:
        raise ValueError("unknown inference policy")
    eligible = [r for r in routes if r["wave"] and (not task["model"] or r["model"] == task["model"])
                and (r["local"] or (policy != "local-only" and 0 < r["cost_usd"] <= budget))]

    def rank(r):
        stats = r["stats"]
        eta = r["estimate_s"] if r["estimate_s"] is not None else math.inf
        price = r["cost_usd"]
        # Always prefer a qualified, on-time option. Never buy remote capacity on speculation.
        delay = {True: 0, None: 1, False: 2}[r["meets_deadline"]]
        order = {"performance": (eta, price), "economy": (price, eta),
                 "local-only": (eta, price), "local-preferred": (not r["local"], eta)}[policy]
        # A history of cache hits breaks ties only. Never promise that a prefix is resident.
        reuse = (stats.get("cached_pct") or 0) if task.get("prefix_tokens") and r["local"] else 0
        return delay, order, stats["failures"] / max(1, stats["calls"]), -stats["verified"], -reuse, r["worker"]

    ready = min(eligible, key=rank, default=None)
    if ready and not ready["local"] and not ready["meets_deadline"]:
        ready = min((r for r in eligible if r["local"]), key=rank, default=None)
    action = ("defer" if not ready else "pilot" if ready["estimate_s"] is None else
              "split" if ready["wave"] < task["requests"] else "fits")
    why = ("No eligible route. Review capacity, model, timing and policy." if not ready else
           ready["worker"] + " · " + ". ".join(ready["reasons"]) + ".")
    if ready and task.get("prefix_tokens") and ready["local"]:
        why += " Measured cache reuse breaks ties only. Prefix residency is unknown."
    return dict(policy=policy, workload=task, advisory=True, action=action,
                worker=ready["worker"] if ready else None, wave=ready["wave"] if ready else 0,
                estimate_s=ready["estimate_s"] if ready else None,
                estimated_api_usd=ready["cost_usd"] if ready else None,
                reason=why, routes=routes)


def simulate(task, policy="local-only", budget=1):
    """Fixed synthetic fixtures exercise the production selector with no provider I/O."""
    routes = []
    for name, local, free, speed, rate in (("sim-lab", True, 8, 20, 0),
                                            ("sim-device", True, 2, 50, 0),
                                            ("sim-cloud", False, 32, 80, 2)):
        seconds = (task["input_tokens"] / 800 + task["output_tokens"] / speed)
        stats = history([dict(ok=True, verified=False, duration=seconds * factor,
                              incoming=task["input_tokens"], outgoing=task["output_tokens"])
                         for factor in (.8, .95, 1, 1, 1.1)], task)
        pool = dict(name=name, signal="simulated", used=0, capacity=free, limit=free, batch_free=free, free=free)
        cost = rate * (task["input_tokens"] + task["output_tokens"]) * task["requests"] / 10**6
        if not local and (policy == "local-only" or cost > budget):
            continue
        routes.append(candidate(task, stats, worker=name, model="simulation", local=local, pool=pool, units=1,
                                metrics=None, timeout=3600, cost=cost))
    return choose(task, policy, routes, budget) | {"mode": "synthetic · no providers contacted"}
