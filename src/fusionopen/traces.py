"""Local, deterministic trace replay and evaluation. No adapters, checkout or shell."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
import math

from . import config, ledger
from .inference import binding

MAX_EVENTS = 4096


def _number(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}")
    return value


def _runs(db, project, limit=30, run=None):
    _number(limit, "limit", 1, 100)
    if not isinstance(project, str) or not (p := config.load_projects().get(project)):
        raise ValueError("choose a registered project")
    if run is not None and (not isinstance(run, str) or not run or len(run) > 160):
        raise ValueError("invalid run")
    # Historical coordinator rows can only be joined to their original registered directory.
    # Direct, unbound legacy runs have no proof of origin.
    rows = db.execute("""select r.id,r.created,r.finished,r.pattern,r.effort,r.status,t.contract,
                              j.created queued,d.lane
        from runs r left join trace_runs t on t.run_id=r.id left join jobs j on j.id=r.id
        left join dispatch d on d.job=r.id
        where r.project=? and (t.binding=? or
           (t.run_id is null and j.workspace=? and j.project=r.project))
        and (? is null or r.id=?) order by r.created desc,r.id desc limit ?""",
        (project, binding(p), str(p.path.resolve()), run, run, limit)).fetchall()
    if run is not None and not rows:
        raise ValueError("run unavailable for this project")
    return rows


def _legacy(db, row):
    events = [(row["created"], "start", {"pattern": row["pattern"], "effort": row["effort"]})]
    for a in db.execute("""select a.id,worker,role,ok,rate_limited,started,finished,
                     u.model,u.provider,u.input_tokens,u.cached_tokens,u.output_tokens,u.total_tokens
                     from attempts a left join attempt_usage u on u.attempt=a.id
                     where run_id=? order by a.id limit ?""", (row["id"], MAX_EVENTS)):
        events.append((a["started"], "call", dict(call=a["id"], worker=a["worker"], role=a["role"],
                                                  model=a["model"], provider=a["provider"])))
        if a["finished"] is not None:
            events.append((a["finished"], "result", dict(
                call=a["id"], ms=max(0, round(1000 * (a["finished"]-a["started"]))), ok=bool(a["ok"]),
                failure=None if a["ok"] else "rate_limit" if a["rate_limited"] else "worker_error",
                **{k: a[k] for k in ("input_tokens", "cached_tokens", "output_tokens", "total_tokens")})))
    for c in db.execute("select created,passed from checks where run_id=? order by id limit ?",
                        (row["id"], MAX_EVENTS)):
        events.append((c["created"], "check", dict(phase="historical", passed=bool(c["passed"]))))
    events.sort(key=lambda x: x[0])
    events.append((row["finished"] or events[-1][0], "status", dict(state=row["status"])))
    return events


def _events(db, row):
    if row["contract"] is None:
        data = _legacy(db, row)
    else:
        data = []
        for e in db.execute("select * from trace_events where run_id=? order by seq limit ?",
                            (row["id"], MAX_EVENTS + 1)):
            facts = json.loads(e["facts"]) if e["facts"] else {"state": e["state"]}
            if e["kind"] == "call":
                facts["call"] = e["seq"]
            data.append((e["at"], e["kind"], facts))
    if not data or len(data) > MAX_EVENTS:
        raise ValueError("trace missing or too large for complete replay")
    steps, numbers, seen, elapsed = [], {}, set(), 0
    for at, kind, facts in data:
        elapsed = max(elapsed, round(1000 * (at - row["created"])))
        if kind == "call":
            numbers[facts["call"]] = len(numbers) + 1
            signature = facts.pop("signature", None)
            if signature:
                facts["repeated"] = signature in seen
                seen.add(signature)
        if facts.get("call") is not None:
            if facts["call"] not in numbers:
                raise ValueError("trace refers to a missing call")
            facts["call"] = numbers[facts["call"]]
        steps.append(dict(step=len(steps)+1, at_ms=elapsed, kind=kind, **facts))
    return steps


def _reduce(row, events):
    """Fold only the visible prefix. Never consult today's worker registry or a future winner."""
    calls, checks, failures = {}, [], Counter()
    state, selected, finished = "running", None, None
    isolated = events[0].get("isolated", False)
    for e in events:
        kind = e["kind"]
        if kind == "call":
            calls[e["call"]] = dict(e)
        elif kind == "result":
            calls[e["call"]].update({k: v for k, v in e.items() if k not in ("step", "kind", "at_ms")})
            if e.get("failure"):
                failures[e["failure"]] += 1
        elif kind == "edit" and not e["changed"]:
            failures["no_change"] += 1
        elif kind == "check":
            checks.append(e)
            if e["passed"] is False:
                failures["quality" if e["phase"] == "quality" else "verification"] += 1
            if e.get("call") and e["phase"] in ("candidate", "objective"):
                call = calls[e["call"]]
                if isolated and call.get("ok") and not call.get("readonly") and e["passed"] is not None:
                    call["test_passed"] = e["passed"]
        elif kind == "error":
            failures[e["failure"]] += 1
        elif kind == "review" and not e["accepted"]:
            failures["review_rejected" if e["accepted"] is False else "review_unavailable"] += 1
        elif kind == "gate":
            selected = e["selected"]
            if not e["policy_ok"]:
                failures["policy"] += 1
            if not e["review_ok"]:
                failures["review_incomplete"] += 1
        elif kind == "status":
            state = e["state"]
            # Owner decisions may arrive days later. Preserve their time in the timeline only.
            if state != "running" and finished is None:
                finished = e["at_ms"]
    if state in ("failed", "held", "blocked", "interrupted") and not failures:
        failures["unclassified"] += 1
    calls = list(calls.values())
    # In a fanout, completion order does not identify which branch was selected.
    applicable = [c for c in checks if c["phase"] != "candidate" or not selected or
                  (c.get("call") and calls[c["call"] - 1]["worker"] == selected)]
    checked = applicable[-1]["passed"] if applicable else None
    if any(c["phase"] == "integration" and c["passed"] is False for c in applicable):
        checked = False
    if row["contract"] is None:
        checked = None
    elif row["pattern"] == "fanout" and not selected:
        # A failed fanout with explicit failures has no winning branch. Never
        # credit a passing candidate while selection is still outstanding.
        checked = False if state == "failed" and checks and all(c["passed"] is False for c in checks) else None
    known = [c["total_tokens"] for c in calls if c.get("total_tokens") is not None]
    prompt = [c["prompt_bytes"] for c in calls if c.get("prompt_bytes") is not None]
    repeat = sum(c.get("prompt_bytes", 0) for c in calls if c.get("repeated"))
    summary = dict(run=row["id"], created=row["created"], pattern=row["pattern"], effort=row["effort"],
                   lane=row["lane"], coverage="recorded" if row["contract"] else "historical",
                   queue_ms=max(0, round((row["created"]-row["queued"])*1000)) if row["queued"] else None,
                   state=state, steps=len(events), elapsed_ms=events[-1]["at_ms"] if finished is None else finished,
                   calls=len(calls),
                   completed=sum("ok" in c for c in calls), selected=selected, checks=len(checks),
                   last_check=checked, failures=dict(failures), tokens_reported=len(known),
                   total_tokens=sum(known) if known and len(known) == len(calls) else None,
                   measured_tokens=sum(known) if known else None, prompt_bytes=sum(prompt) if prompt else None,
                   repeated_bytes=repeat if prompt else None)
    return summary, calls


def _snapshot(db, row):
    events = _events(db, row)
    summary, calls = _reduce(row, events)
    return summary, calls, events


def _compare(before, after):
    def delta(key):
        a, b = before[key], after[key]
        return b-a if a is not None and b is not None else None
    return dict(baseline=before["run"], candidate=after["run"],
                regression=before["last_check"] is True and after["last_check"] is False,
                baseline_check=before["last_check"], candidate_check=after["last_check"],
                delta_ms=delta("elapsed_ms"), delta_tokens=delta("total_tokens"),
                delta_calls=delta("calls"), delta_prompt_bytes=delta("prompt_bytes"))


def replay(project, run, *, step=None, max_tokens=None, max_ms=None, require_check=False, baseline=None):
    """Reconstruct an observed prefix and evaluate offline gates. No prediction or re-execution."""
    if run is None or type(require_check) is not bool:
        raise ValueError("provide a run and a boolean verification setting")
    for amount, name in ((max_tokens, "max_tokens"), (max_ms, "max_ms")):
        if amount is not None:
            _number(amount, name, 0, 10**15)
    comparison = None
    with ledger.db() as db:
        db.execute("begin")
        row = _runs(db, project, 1, run)[0]
        events = _events(db, row)
        if step is not None:
            events = events[:_number(step, "step", 1, len(events))]
        summary, calls = _reduce(row, events)
        if baseline is not None:
            other = _runs(db, project, 1, baseline)[0]
            if (step is not None or not row["contract"] or row["contract"] != other["contract"] or
                    other["created"] >= row["created"] or not other["finished"] or not row["finished"]):
                raise ValueError("compare completed runs with the same task, pattern, effort and check, older first")
            comparison = _compare(_snapshot(db, other)[0], summary)
    reasons = []
    if max_tokens is not None:
        if summary["total_tokens"] is None:
            reasons.append("missing_usage")
        elif summary["total_tokens"] > max_tokens:
            reasons.append("token_budget")
    if max_ms is not None and summary["elapsed_ms"] > max_ms:
        reasons.append("time_budget")
    if require_check and summary["last_check"] is not True:
        reasons.append("no_passing_check")
    content = dict(schema=1, project=project, summary=summary, timeline=events, calls=calls)
    digest = hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return dict(**content, digest=digest, comparison=comparison, dispatch=False,
                simulation=dict(max_tokens=max_tokens, max_ms=max_ms, require_check=require_check,
                                holds=reasons, within_limits=not reasons))


def _scorecard(key, calls):
    worker, model, provider, role = key
    times = sorted(c["ms"] for c in calls if "ms" in c)
    tests = [c["test_passed"] for c in calls if "test_passed" in c]
    totals = [c["total_tokens"] for c in calls if c.get("total_tokens") is not None]
    context = [c["prompt_bytes"] for c in calls if "prompt_bytes" in c]
    failures = Counter(c["failure"] for c in calls if c.get("failure"))
    cached = [c["cached_tokens"] for c in calls if c.get("cached_tokens") is not None]
    return dict(worker=worker, model=model, provider=provider, role=role, calls=len(calls),
                completed=len(times), ok=sum(bool(c.get("ok")) for c in calls),
                failures=dict(failures), checked=len(tests), passed=sum(tests),
                pass_percent=round(100*sum(tests)/len(tests), 1) if tests else None,
                ms=sum(times), p95_ms=times[math.ceil(.95*len(times))-1] if times else None,
                measured_tokens=sum(totals) if totals else None, tokens_reported=len(totals),
                measured_cached_tokens=sum(cached) if cached else None, cache_reported=len(cached),
                total_tokens=sum(totals) if len(totals) == len(calls) else None,
                prompt_bytes=sum(context) if context else None,
                repeated_bytes=sum(c.get("prompt_bytes", 0) for c in calls if c.get("repeated")) if context else None,
                tools=sum(c.get("tools", 0) for c in calls), denied=sum(c.get("denied", 0) for c in calls))


def report(project, limit=30):
    """Group by the observed worker, model, provider and role, without changing routing."""
    groups, failures, previous = defaultdict(list), Counter(), {}
    runs, comparisons = [], []
    with ledger.db() as db:
        db.execute("begin")
        for row in reversed(_runs(db, project, limit)):
            summary, calls, _ = _snapshot(db, row)
            for c in calls:
                groups[c["worker"], c["model"], c["provider"], c["role"]].append(c)
            failures.update(summary["failures"])
            contract = row["contract"]
            if contract and row["finished"]:
                prior = previous.get(contract)
                if prior and prior["created"] < row["created"]:
                    summary["baseline"] = prior["run"]
                    comparisons.append(_compare(prior, summary))
                previous[contract] = summary
            runs.append(summary)
    cards = [_scorecard(k, v) for k, v in groups.items()]
    cards.sort(key=lambda c: (-c["calls"], c["worker"], c["role"]))
    return dict(schema=1, project=project, runs=runs[::-1], scorecards=cards,
                failures=dict(failures), comparisons=comparisons[::-1],
                regressions=sum(d["regression"] for d in comparisons), dispatch=False)


def dataset(project, limit=100):
    """Numeric calibration records. Keep all attempts for a given task contract in one split."""
    records, groups = [], {}
    with ledger.db() as db:
        db.execute("begin")
        for row in reversed(_runs(db, project, limit)):
            if not row["contract"] or not row["finished"]:
                continue
            summary, calls, _ = _snapshot(db, row)
            if (summary["state"] in ("blocked", "interrupted", "running", "held") or
                    summary["completed"] != summary["calls"] or
                    {"scope", "policy", "review_incomplete"} & summary["failures"].keys()):
                continue
            for c in calls:
                if "test_passed" not in c:
                    continue
                group = groups.setdefault(row["contract"], len(groups))
                records.append(dict(schema=1, group=group, label="pass" if c["test_passed"] else "fail",
                                    features={k: c.get(k) for k in ("prompt_bytes", "output_bytes", "input_tokens",
                                              "output_tokens", "cached_tokens", "total_tokens", "ms", "tools",
                                              "denied", "refused", "image", "repeated")}))
    split = max(1, len(groups)*4//5)
    for record in records:
        record["split"] = "train" if record["group"] < split else "holdout"
    return dict(schema=1, examples=records, groups=len(groups),
                passed=sum(r["label"] == "pass" for r in records),
                failed=sum(r["label"] == "fail" for r in records),
                one_class=len({r["label"] for r in records}) < 2, training=False, dispatch=False)


def commands(sub):
    def invoke(a):
        if a.action == "replay":
            result = replay(a.project, a.run, step=a.step, max_ms=a.max_ms, max_tokens=a.max_tokens,
                            require_check=a.require_check, baseline=a.baseline)
        elif a.action == "dataset":
            result = dataset(a.project, a.limit)
            if a.jsonl:
                for example in result["examples"]:
                    print(json.dumps(example, sort_keys=True))
                return
        else:
            result = report(a.project, a.limit)
        print(json.dumps(result, indent=2, sort_keys=True))

    actions = sub.add_parser("trace", help="inspect executions and replay recorded decisions offline").add_subparsers(
        dest="action", required=True)
    for op in ("report", "replay", "dataset"):
        p = actions.add_parser(op)
        p.add_argument("project")
        p.set_defaults(fn=invoke)
        if op == "replay":
            p.add_argument("run")
            p.add_argument("--step", type=int, help="stop after this event, starting at 1")
            p.add_argument("--baseline", help="older matched run to compare")
            p.add_argument("--max-tokens", type=int)
            p.add_argument("--max-ms", type=int)
            p.add_argument("--require-check", action="store_true")
        else:
            p.add_argument("--limit", type=int, default=100 if op == "dataset" else 30)
        if op == "dataset":
            p.add_argument("--jsonl", action="store_true", help="write only labeled rows to stdout")
