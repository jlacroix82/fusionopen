"""Offline, repeatable quality checks. Analysis never runs project or model code."""
from __future__ import annotations

import json
import time
from collections import defaultdict

from . import evidence, ledger
from .evidence import require

WINDOW = 64
# Diagnostic flags are review prompts. Only explicit numeric rules can gate a test.
FINDINGS = {
    "missing_report": ("Coverage", "Recover the missing report before comparing these builds."),
    "unverified": ("Evidence", "Inspect the artifact, measurements and test receipts. Withhold the build."),
    "claim_gap": ("Director", "Compare the director’s missing or unsupported numbers against the candidate measurements."),
    "protocol_change": ("Measurement", "Repeat both builds under the same protocol, units and sample count."),
    "duplicate_artifact": ("Evidence", "Check whether the same artifact was submitted under several build numbers."),
    "no_frames": ("Visual review", "Collect matched captures before judging an appearance claim."),
    "producer_warning": ("Visual review", "Inspect the frames flagged by the producer before judging this take."),
    "bank_decline": ("Gameplay", "Replay the paired courses and compare the reward for banking against speed."),
    "strategy_loss": ("Gameplay", "Check which courses lost a viable strategy."),
    "proxy_tradeoff": ("Cross-check", "The visual score rose while banking fell. Review both gameplay and matched video."),
    "slower_tail": ("Performance", "Profile the full race at the same settings. Separate preview timing from race timing."),
}


def _encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(data):
    return evidence.digest(_encode(data).encode())


def _contract(limits, metrics):
    require(isinstance(limits, dict) and len(limits) <= 8, "choose at most eight limits")
    rules = {}
    for key, bound in sorted(limits.items()):
        require(key in metrics and isinstance(bound, dict) and set(bound) in ({"min"}, {"max"}),
                "each limit needs a measurement from the first verified build and either min or max")
        direction, target = next(iter(bound.items()))
        rules[key] = {direction: evidence.number(target),
                      "match": {k: v for k, v in metrics[key].items() if k != "value"}}
    return rules


def failures(rules, metrics):
    """Apply the exact same checks to historical and newly measured candidates."""
    problems = {}
    for name, rule in rules.items():
        sample = metrics.get(name)
        if sample is None:
            problems[name] = "missing"
        elif {k: v for k, v in sample.items() if k != "value"} != rule["match"]:
            problems[name] = "incompatible"
        elif "min" in rule and sample["value"] < rule["min"]:
            problems[name] = "below minimum"
        elif "max" in rule and sample["value"] > rule["max"]:
            problems[name] = "above maximum"
    return problems


def _signals(record, previous, race):
    flags = []
    if not record["frame_digests"]:
        flags.append("no_frames")
    if race and record["producer_frame_checks"]["passed"] < record["producer_frame_checks"]["examined"]:
        flags.append("producer_warning")
    if previous:
        pair = evidence.comparison(previous, record)
        if pair["incomparable"]:
            flags.append("protocol_change")
        if race:
            delta = pair["deltas"]
            if delta.get("bank_advantage_points", 0) < 0:
                flags.append("bank_decline")
                if delta.get("candidate_visual_score", 0) > 0:
                    flags.append("proxy_tradeoff")
            if delta.get("both_strategies_viable", 0) < 0:
                flags.append("strategy_loss")
            if delta.get("frame_p95_ms", 0) > 0:
                flags.append("slower_tail")
    return flags


def _claims(name, rows):
    """Only count numeric evaluations bound to the same two verified records."""
    indexed = {r["build"]: r for r in rows if "fingerprint" in r}
    with ledger.db() as con:
        for entry in con.execute("""select s.baseline,s.candidate,s.comparison,
            json_extract(r.evidence,'$.evaluation.matched') matched,
            json_extract(r.evidence,'$.evaluation.total') total
            from review_sources s join director_reviews r using(objective)
            where s.experiment=? and s.candidate between ? and ?""", (name, rows[0]["build"], rows[-1]["build"])):
            left, right = indexed.get(entry["baseline"]), indexed.get(entry["candidate"])
            if not left or not right or not entry["total"]:
                continue
            pair = json.loads(entry["comparison"])["pair"]
            if left["fingerprint"] != _digest(pair["baseline"]) or right["fingerprint"] != _digest(pair["candidate"]):
                continue
            totals = right.setdefault("claims", dict(matched=0, total=0))
            totals["matched"] += entry["matched"]
            totals["total"] += entry["total"]
            if entry["matched"] < entry["total"] and "claim_gap" not in right["flags"]:
                right["flags"].append("claim_gap")


def _summary(report):
    groups = defaultdict(list)
    rows = report["builds"]
    for row in rows:
        for flag in row["flags"]:
            groups[flag].append(row["build"])
        for key, reason in row.get("failures", {}).items():
            groups[key + " · " + reason].append(row["build"])
    findings = []
    for key, builds in sorted(groups.items(), key=lambda x: (-len(x[1]), x[0])):
        category, action = FINDINGS.get(key, ("Limit", "Recheck the measured value and protocol against the pinned limit."))
        findings.append(dict(key=key, category=category, action=action, builds=builds, count=len(builds)))
    return dict(checked=sum("metrics" in r for r in rows), total=len(rows),
                held=sum(r["state"] == "held" for r in rows), findings=findings)


def scan(name, *, limits=None, reuse=None, through=None):
    """Read once per build. Save an immutable, content-addressed window of indexed results."""
    require(reuse is None or limits is None, "choose new limits or reuse a report")
    rules = None
    if reuse is not None:
        rules = report(name, reuse)["rules"]
    src = evidence.source(name)
    missing = set(src.status.get("without_race_reports", [])) - src.index.keys()
    ids = sorted(missing | src.index.keys())
    if through is not None:
        end = evidence.identifier(through)
        ids = [i for i in ids if i <= end]
    require(ids, "no indexed builds in range")
    rows, seen, previous = [], {}, None
    for build in ids[-WINDOW:]:
        if previous and previous["build"] + 1 != build:
            previous = None
        row = dict(build=build, state="held", flags=[])
        rows.append(row)
        if build in missing:
            row["flags"].append("missing_report")
            previous = None
            continue
        try:
            record = evidence._read(lambda: src.verify(build))
        except ValueError:
            row["flags"].append("unverified")
            previous = None
            continue
        if rules is None:
            rules = _contract({} if limits is None else limits, record["metrics"])
        issues = failures(rules, record["metrics"])
        flags = _signals(record, previous, src.kind == "godot-race")
        sha = record["sha256"]
        if sha in seen:
            flags.append("duplicate_artifact")
            row["same_as"] = seen[sha]
        else:
            seen[sha] = build
        row.update(state="held" if issues else ("within_limits" if rules else "checked"),
                   baseline=previous["build"] if previous else None, sha256=sha, flags=flags,
                   failures=issues, metrics=record["metrics"], frames=len(record["frame_digests"]),
                   fingerprint=_digest(record))
        previous = record
    require(rules is not None or limits is None or limits == {}, "no verified build to define the limits")
    _claims(name, rows)
    body = dict(schema=1, experiment=name, format=src.kind, rules=rules or {}, builds=rows,
                earlier=len(ids)-len(rows), rerun=False, visual_judgment=False)
    body.update(_summary(body))
    rid = "qc-" + _digest(body)
    with ledger.db(write=True) as con:
        con.execute("insert or ignore into quality_reports values(?,?,?,?)", (rid, name, time.time(), _encode(body)))
    return report(name, rid)


def history(name):
    with ledger.db() as con:
        rows = con.execute("""select id,created,json_extract(report,'$.total') total,
            json_extract(report,'$.checked') checked,json_extract(report,'$.held') held,
            json_extract(report,'$.builds[0].build') first,json_extract(report,'$.builds[#-1].build') last
            from quality_reports where experiment=? order by created desc,rowid desc limit 30""",
                           (evidence.label(name),))
        return [dict(row) for row in rows]


def available():
    """List recent contracts for explicit selection on a new draft."""
    with ledger.db() as con:
        rows = con.execute("""select id,experiment,json_extract(report,'$.rules') rules
                              from quality_reports where json_extract(report,'$.rules')!='{}'
                              order by created desc,rowid desc limit 30""")
        return [dict(row, rules=json.loads(row["rules"])) for row in rows]


def _load(con, rid):
    require(isinstance(rid, str), "choose a saved report")
    row = con.execute("select * from quality_reports where id=?", (rid,)).fetchone()
    require(row, "unknown quality report")
    body = json.loads(row["report"])
    require("qc-" + _digest(body) == rid and body["schema"] == 1, "quality report changed")
    return dict(body, id=rid, created=row["created"])


def report(name, rid):
    with ledger.db() as con:
        result = _load(con, rid)
    require(result["experiment"] == evidence.label(name), "report belongs to a different experiment")
    return result


def check(name, rid, build):
    """Recheck on disk, including the identity of any previously scanned build."""
    saved = report(name, rid)
    require(saved["rules"], "choose a report with limits")
    current = evidence.verify(name, build)
    old = next((r for r in saved["builds"] if r["build"] == build), None)
    require(old is None or old.get("fingerprint") == _digest(current),
            "saved evidence changed or previously unavailable, scan again")
    problems = failures(saved["rules"], current["metrics"])
    return dict(experiment=name, report=rid, build=build, sha256=current["sha256"],
                state="held" if problems else "within_limits", failures=problems, visual_judgment=False,
                metrics={key: current["metrics"].get(key) for key in saved["rules"]})


def propose(name, rid, project, key):
    """Only owner interfaces may propose a cited lesson. Publication remains a separate decision."""
    from . import team
    saved = report(name, rid)
    finding = next((f for f in saved["findings"] if f["key"] == key), None)
    require(finding, "unknown finding")
    text = f"{name} · {key} in {finding['count']} of {saved['total']} indexed builds. {finding['action']}"
    detail = "Builds " + ", ".join(map(str, finding["builds"]))
    if finding["category"] == "Limit":
        detail += "\n" + _encode(saved["rules"][key.split(" · ")[0]])
    return team.remember(project, text, f"quality/{name}/{rid}/{key}", detail, proposal=True)


def page(name, rid=None, offset=0, limit=8):
    """A compact read-only view for a director, with bounded examples and no raw log text."""
    require(type(offset) is int and 0 <= offset < WINDOW and type(limit) is int and 1 <= limit <= 8,
            "choose 1–8 builds and a valid offset")
    if rid is None:
        return dict(experiment=name, reports=history(name))
    data = report(name, rid)
    rows = data.pop("builds")
    data["builds"] = [{k: v for k, v in r.items() if k != "metrics"} for r in rows[offset:offset+limit]]
    data["next_offset"] = offset+limit if offset+limit < len(rows) else None
    return data


def commands(sub):
    parent = sub.add_parser("quality", help="learn from saved evidence and replay a fixed set of limits")
    actions = parent.add_subparsers(dest="operation", required=True)

    def invoke(a):
        if a.operation == "scan":
            limits = evidence.decode(a.limits) if a.limits is not None else None
            require(a.limits is None or isinstance(limits, dict), "expected a JSON object")
            out = scan(a.name, limits=limits, reuse=a.reuse, through=a.through)
        elif a.operation == "history":
            out = history(a.name)
        elif a.operation == "show":
            out = report(a.name, a.report)
        elif a.operation == "propose":
            out = {"proposal": propose(a.name, a.report, a.project, a.key)}
        else:
            out = check(a.name, a.report, a.build)
        print(ledger.dumps(out))
        if a.operation == "check" and out["state"] != "within_limits":
            raise SystemExit(1)

    for op in ("scan", "history", "show", "propose", "check"):
        p = actions.add_parser(op)
        p.set_defaults(fn=invoke)
        p.add_argument("name", help="registered experiment")
        if op == "scan":
            group = p.add_mutually_exclusive_group()
            group.add_argument("--limits", help="JSON metric limits to pin to the first verified protocol")
            group.add_argument("--reuse", help="reuse a saved report's exact limits and protocols")
            p.add_argument("--through", type=int, help="last build in the window")
        if op in ("show", "propose", "check"):
            p.add_argument("report")
        if op == "check":
            p.add_argument("build", type=int)
        if op == "propose":
            p.add_argument("project")
            p.add_argument("key", help="exact finding key from the report")
