"""Owner-linked engineering evidence. All recommendations are advisory."""
from __future__ import annotations

import itertools
import json
import statistics
import time

from . import config, evidence, inference, ledger, quality
from .evidence import require

BANK = "bank_advantage_points"


def _scope(cfg, name):
    return inference.binding(inference._project(cfg, name))


def _source(db, experiment):
    row = db.execute("select * from experiments where name=?", (experiment,)).fetchone()
    return quality._digest(list(row)) if row else None


def _same_link(before, after):
    """A routine poll advances checked without revising the evidence or its scope."""
    if before is None or after is None:
        return before is after
    return (before.keys() == after.keys() and
            all(before[key] == after[key] for key in before.keys() if key != "checked"))


def _binding(db, cfg, name):
    row = db.execute("select * from learning_projects where project=?", (name,)).fetchone()
    if not row or name not in cfg.projects or row["binding"] != _scope(cfg, name):
        return None
    report = quality._load(db, row["report"])
    if row["source"] != _source(db, report["experiment"]):
        return None
    data = json.loads(row["data"])
    require(quality._digest([row["report"], data]) == row["checksum"], "learning snapshot changed")
    require(row["contract"] == quality._digest(report["rules"]), "learning contract changed")
    return row, report, data


def _verified(src, row):
    item = evidence._read(lambda: src.verify(row["build"]))
    require(quality._digest(item) == row["fingerprint"], "evidence changed, rescan the experiment")
    return item


def _courses(src, row):
    from . import race_evidence
    n = row["build"]
    report = src.read(f"reports/night{n:02d}-surge.json")
    require(report["round"] == n and report["sha256"] == row["sha256"], "course identity mismatch")
    metrics = race_evidence._strategies(src, n, report["ab"])
    require(all(row["metrics"][key] == value for key, value in metrics.items()), "course metrics changed")
    return [r["deltaPoints"] for r in report["ab"]["results"]]


def _calibrate(courses):
    """Compare every course subset to its own eight-course result. No extrapolation to unseen builds."""
    errors = []
    for size in (1, 2, 4, 6, 8):
        delta = [abs(round(statistics.mean(sample)) - round(statistics.mean(scores)))
                 for scores in courses for sample in itertools.combinations(scores, size)]
        errors.append(dict(courses=size, comparisons=len(delta), mean_error=round(statistics.mean(delta), 2)))
    return errors


def _eligible(report):
    # One row per artifact, excluding a duplicate even if the duplicate has a new build number.
    seen = set()
    rows = {}
    for row in report["builds"]:
        if not row.get("metrics") or row["sha256"] in seen:
            continue
        seen.add(row["sha256"])
        failures = quality.failures(report["rules"], row["metrics"])
        if "incompatible" in failures.values() or "missing" in failures.values():
            continue
        rows[row["build"]] = row
    return rows


def _values(row, rules):
    return {key: row["metrics"][key]["value"] for key in rules}


def _change(a, b, rules):
    better, worse, changes = [], [], {}
    for key, rule in rules.items():
        diff = b["metrics"][key]["value"] - a["metrics"][key]["value"]
        if diff:
            changes[key] = diff
            (better if (diff > 0) == ("min" in rule) else worse).append(key)
    return dict(baseline=a["build"], candidate=b["build"], deltas=changes, improved=better, regressed=worse,
                failed=sorted(b["failures"]), eligible=bool(better and not worse and not b["failures"]))


def _analyze(src, report):
    rules = report["rules"]
    rows = _eligible(report)
    require(rows, "no comparable checked artifacts")
    courses, changes = {}, []
    for n, row in rows.items():
        _verified(src, row)
        if src.kind == "godot-race" and BANK in rules:
            courses[str(n)] = evidence._read(lambda: _courses(src, row))
        if row["baseline"] in rows:
            changes.append(_change(rows[row["baseline"]], row, rules))
    lessons = []
    for key, rule in rules.items():
        latest = list(rows.values())[-1]
        prev = [c for c in changes if key in c["regressed"]]
        goal = "min" if "min" in rule else "max"
        lessons.append(dict(metric=key, direction=goal, limit=rule[goal], unit=rule["match"]["unit"],
                            latest=latest["metrics"][key]["value"], failures=sum(key in r["failures"] for r in rows.values()),
                            regressions=len(prev), recent=[c["candidate"] for c in prev[-3:]]))
    return dict(courses=courses, changes=changes, lessons=lessons,
                calibration=_calibrate(courses.values()) if courses else [],
                comparable=len(rows), excluded=len(report["builds"])-len(rows),
                latest=max(rows), passed=sum(not r["failures"] for r in rows.values()))


def link(project, experiment, report_id, *, share=False, follow=False, previous=None):
    """Expensive cross-checks happen outside write transactions. Pin only a complete snapshot."""
    scope = _scope(config.load(), project)
    report = quality.report(experiment, report_id)
    require(report["rules"], "pin numeric quality limits before learning")
    with ledger.db() as db:
        source = _source(db, experiment)
        prior = db.execute("select * from learning_projects where project=?", (project,)).fetchone()
    require(source and (previous is None or _same_link(previous, prior)), "learning source changed")
    data = _analyze(evidence.source(experiment), report)
    with ledger.db(write=True) as db:
        current = db.execute("select * from learning_projects where project=?", (project,)).fetchone()
        require(_scope(config.load(), project) == scope and _source(db, experiment) == source and
                _same_link(prior, current), "learning link changed during verification")
        db.execute("insert or replace into learning_projects values(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (project, scope, source, report_id, quality._digest(report["rules"]), quality._encode(data),
                    quality._digest([report_id, data]), int(share), time.time(),
                    int(follow), time.time(), "current" if follow else "pinned"))
    return recall(project)


def unlink(project):
    with ledger.db(write=True) as db:
        removed = db.execute("delete from learning_projects where project=?", (project,)).rowcount
    return dict(removed=bool(removed))


def context(project):
    with ledger.db() as db:
        db.execute("begin")
        linked = _binding(db, config.load(), project)
    require(linked, "no current learning link")
    return linked


def refresh(project):
    row, old, _ = context(project)
    new = quality.scan(old["experiment"], reuse=old["id"])
    return _advance(project, row, old, new)


def _advance(project, row, old, new):
    require(old["rules"] == new["rules"] and old["format"] == new["format"], "different quality contract")
    fresh = _eligible(new)
    require(fresh and max(fresh) >= max(_eligible(old)), "no current results, keeping previous link")
    for n, prior in _eligible(old).items():
        if n >= new["builds"][0]["build"]:
            require(n in fresh and prior["fingerprint"] == fresh[n]["fingerprint"], "history changed, relink explicitly")
    require(set(fresh).intersection(_eligible(old)), "no overlapping evidence, relink explicitly")
    require(new["builds"][-1]["build"] in fresh, "latest evidence unavailable")
    return link(project, old["experiment"], new["id"], share=bool(row["shared"]),
                follow=bool(row["follow"]), previous=row)


def follow_once():
    """Consider one owner's latest quality scan. Do not scan arbitrary folders or start jobs."""
    with ledger.db() as db:
        row = db.execute("select * from learning_projects where follow=1 order by checked, project limit 1").fetchone()
        if not row:
            return None
    project, state = row["project"], "current"
    try:
        prior, old, _ = context(project)
        if prior != row:
            return None
        with ledger.db() as db:
            rid = db.execute("""select id from quality_reports where experiment=? and created>?
                             order by created desc,rowid desc limit 1""", (old["experiment"], old["created"])).fetchone()
            new = quality._load(db, rid[0]) if rid else None
        if new and new["builds"][-1]["build"] >= old["builds"][-1]["build"]:
            _advance(project, row, old, new)
            return "updated"
    except (OSError, ValueError):
        state = "review required"
    with ledger.db(write=True) as db:
        if db.execute("select * from learning_projects where project=?", (project,)).fetchone() != row:
            return None
        db.execute("update learning_projects set checked=?,state=? where project=?", (time.time(), state, project))
    return state


def _rate(count, seconds):
    return round(count * 3600 / seconds, 5) if seconds else None


def read(db, cfg, project, *, shared=False, metric=None):
    result = _binding(db, cfg, project)
    if not result:
        return None
    row, report, data = result
    if shared and not row["shared"]:
        return None
    stats = db.execute("""select worker,model,route,count(*) reviewed,sum(accepted) accepted,
                       sum(node_seconds) seconds from learning_reviews
                       where binding=? and source=? and contract=? group by worker,model,route
                       order by reviewed desc, worker, model, route""",
                       (row["binding"], row["source"], row["contract"])).fetchall()
    seconds = sum(s["seconds"] for s in stats)
    accepted = sum(s["accepted"] for s in stats)
    info = {k: data[k] for k in ("comparable", "excluded", "passed", "calibration")}
    info.update(updated=row["updated"], state=row["state"], checked=row["checked"], reviewed=sum(s["reviewed"] for s in stats),
                accepted=accepted, node_seconds=seconds, per_node_hour=_rate(accepted, seconds),
                dispatch=False, automated_training=False, visual_judgment=False,
                regressions=sum(bool(c["regressed"]) for c in data["changes"]),
                failures=sum(bool(r["failures"]) for r in _eligible(report).values()))
    info["mornings"] = [json.loads(item[0]) for item in db.execute("""
        select summary from learning_nights where binding=? and source=? and contract=?
        order by night desc limit 7""", (row["binding"], row["source"], row["contract"]))]
    if shared:
        return info
    info.update(project=project, experiment=report["experiment"], report=report["id"], latest=data["latest"],
                shared=bool(row["shared"]), lessons=data["lessons"], recent=data["changes"][-5:],
                agents=[dict(worker=s["worker"], model=s["model"], reviewed=s["reviewed"],
                             accepted=s["accepted"], node_seconds=s["seconds"],
                             per_node_hour=_rate(s["accepted"], s["seconds"])) for s in stats[:16]])
    if metric is not None:
        info["lessons"] = [r for r in info["lessons"] if r["metric"] == metric]
        require(info["lessons"], "unknown pinned metric")
        info["recent"] = [c for c in data["changes"] if metric in c["regressed"] + c["improved"]][-5:]
    return info


def morning(db, night, start, end):
    """Seal only observed, opted-in evidence. Unknown costs stay unknown."""
    if not db.execute("select 1 from learning_projects").fetchone():
        return
    cfg = config.load()
    for project, in db.execute("select project from learning_projects"):
        if not (entry := _binding(db, cfg, project)):
            continue
        row, report, data = entry
        if row["updated"] >= end:
            continue
        key = (row["binding"], row["source"], row["contract"])
        reviewed, accepted, cost = db.execute("""select count(*),sum(accepted),sum(node_seconds)
            from learning_reviews where binding=? and source=? and contract=? and recorded>=? and recorded<?""",
            (*key, start, end)).fetchone()
        summary = dict(night=night, reviewed=reviewed, accepted=accepted or 0, node_seconds=cost or 0,
                       per_node_hour=_rate(accepted, cost), comparable=data["comparable"], passed=data["passed"],
                       action="Review failing limits" if data["passed"] < data["comparable"] else
                              "Check new outcomes" if reviewed else "Collect independent review and cost")
        db.execute("insert or ignore into learning_nights values(?,?,?,?,?)",
                   (night, *key, ledger.dumps(summary)))


def review_context(cfg, project, worker, experiment=None):
    """Reuse measured facts only within the approved project and a local director route."""
    provider = cfg.providers.get(worker.provider)
    if (worker.type != "api" or not isinstance(provider, dict) or not inference._local(provider)
            or worker.name not in cfg.enabled_workers(project)):
        return None
    with ledger.db() as db:
        db.execute("begin")
        info = read(db, cfg, project.name)
    if not info or (experiment is not None and info["experiment"] != experiment):
        return None
    return {k: info[k] for k in ("comparable", "passed", "lessons", "recent")}


def recall(project, metric=None):
    with ledger.db() as db:
        db.execute("begin")
        info = read(db, config.load(), project, metric=metric)
    require(info, "no current learning link")
    return info


def _require_pair(report, baseline, candidate):
    rows = _eligible(report)
    require(evidence.identifier(baseline) < evidence.identifier(candidate) and
            baseline in rows and candidate in rows, "choose two different, ordered, comparable builds")
    src = evidence.source(report["experiment"])
    _verified(src, rows[baseline])
    _verified(src, rows[candidate])
    return rows[baseline], rows[candidate]


def record(project, baseline, candidate, worker, seconds, decision):
    """Record an explicit human decision. Worker attribution and full cost are supplied by the owner."""
    require(type(seconds) is int and 1 <= seconds <= 10**10, "enter the total measured node-seconds")
    require(decision in ("accept", "reject"), "choose accept or reject")
    row, report, _ = context(project)
    cfg = config.load()
    p = inference._project(cfg, project)
    w = cfg.enabled_workers(p).get(worker)
    require(w, "choose an allowed project worker")
    route = inference.identity(cfg, w)
    left, right = _require_pair(report, baseline, candidate)
    delta = _change(left, right, report["rules"])
    require(decision == "reject" or delta["eligible"], "hold the candidate, limits or improvement not established")
    with ledger.db(write=True) as db:
        current = config.load()
        link_now = _binding(db, current, project)
        target = current.enabled_workers(inference._project(current, project)).get(worker)
        require(link_now and _same_link(row, link_now[0]) and target and inference.identity(current, target) == route,
                "learning context changed")
        added = db.execute("insert or ignore into learning_reviews values(?,?,?,?,?,?,?,?,?,?,?,?)",
                           (row["binding"], row["source"], row["contract"], right["sha256"], left["sha256"],
                            row["report"], worker, w.model or "unspecified", route, int(decision == "accept"),
                            seconds, time.time())).rowcount
        require(added, "candidate already reviewed")
    return dict(delta, decision=decision, dispatch=False)


def dataset(project):
    """Numeric evaluator examples, with a build-order test split. No prompts, scripts or model output."""
    row, report, _ = context(project)
    rows = list(_eligible(report).values())
    src = evidence.source(report["experiment"])
    examples = []
    for i, entry in enumerate(rows):
        _verified(src, entry)
        examples.append(dict(build=entry["build"], split="train" if i < len(rows)*2//3 else "test",
                             measurements=_values(entry, report["rules"]), failures=sorted(entry["failures"]),
                             label="hold" if entry["failures"] else "within_limits"))
    require(_same_link(row, context(project)[0]), "learning context changed")
    return dict(schema=1, report=report["id"], rules=report["rules"], examples=examples,
                purpose="Evaluator calibration only. Numeric thresholds are not human preferences.",
                one_class=len({r["label"] for r in examples}) < 2, training=False)


def screen(courses, samples):
    """First pass only. Identical course order for all entrants. Never approve on partial results."""
    require(isinstance(courses, list) and len(courses) == 4 and
            all(type(i) is int and 1 <= i <= 8 for i in courses) and len(set(courses)) == 4,
            "select four distinct courses from 1 to 8")
    require(isinstance(samples, list) and 1 <= len(samples) <= 64, "choose 1 to 64 candidates")
    ranked = {}
    for entry in samples:
        require(isinstance(entry, dict) and set(entry) == {"build", "points"}, "expected build and points")
        n = evidence.identifier(entry["build"])
        values = entry["points"]
        require(n not in ranked and isinstance(values, list) and len(values) == 4,
                "one score per course and one entry per build")
        ranked[n] = statistics.mean(evidence.number(v) for v in values)
    top = sorted(ranked, key=lambda n: (-ranked[n], n))[:3]
    return dict(courses=courses, considered=len(ranked), finalists=top,
                means=[ranked[n] for n in top], required_courses=8, dispatch=False, approved=False)


def tournament(project, incumbent, candidates, courses):
    """Retrospective selection from artifact-bound, fully evaluated course pairs."""
    link_row, report, data = context(project)
    scores = data["courses"]
    rules = report["rules"]
    require(scores and "min" in rules[BANK], "choose a race report with a banking floor")
    require(str(evidence.identifier(incumbent)) in scores and
            all(str(evidence.identifier(n)) in scores and n > incumbent for n in candidates),
            "choose the incumbent and newer measured challengers")
    samples = [dict(build=n, points=[scores[str(n)][i-1] for i in courses])
               for n in candidates if all(type(i) is int and 1 <= i <= 8 for i in courses)]
    result = screen(courses, samples)
    rows = _eligible(report)
    src = evidence.source(report["experiment"])
    for n in [incumbent, *candidates]:
        _verified(src, rows[n])
        require(evidence._read(lambda: _courses(src, rows[n])) == scores[str(n)], "course history changed")
    finalists = []
    for n in result["finalists"]:
        row = rows[n]
        delta = _change(rows[incumbent], row, rules)
        delta.update(metrics=_values(row, rules), courses=len(scores[str(n)]))
        finalists.append(delta)
    options = [d for d in finalists if d["eligible"]]
    best = max(options, key=lambda d: d["metrics"][BANK], default=None)
    require(_same_link(link_row, context(project)[0]), "learning context changed")
    return dict(screen=result, incumbent=incumbent, finalists=finalists,
                recommended=best["candidate"] if best else incumbent,
                decision="owner review" if best else "retain incumbent",
                dispatch=False, promotion=False)


def commands(sub):
    parent = sub.add_parser("learn", help="link checked evidence, compare candidates and review progress")
    actions = parent.add_subparsers(dest="op", required=True)

    def invoke(a):
        if a.op == "screen":
            data = evidence.decode(a.samples)
            result = screen(a.courses, data)
        elif a.op == "link":
            result = link(a.project, a.experiment, a.report, share=a.share, follow=a.follow)
        elif a.op == "record":
            result = record(a.project, a.baseline, a.candidate, a.worker, a.node_seconds, a.decision)
        elif a.op == "tournament":
            result = tournament(a.project, a.incumbent, a.candidates, a.courses)
        elif a.op == "recall":
            result = recall(a.project, a.metric)
        else:
            result = {"unlink": unlink, "dataset": dataset, "refresh": refresh}[a.op](a.project)
        print(ledger.dumps(result))

    for op in ("link", "unlink", "refresh", "recall", "record", "dataset", "screen", "tournament"):
        p = actions.add_parser(op)
        p.set_defaults(fn=invoke)
        if op != "screen":
            p.add_argument("project")
        if op == "link":
            p.add_argument("experiment")
            p.add_argument("report")
            p.add_argument("--share", action="store_true", help="also expose counts to authorized research readers")
            p.add_argument("--follow", action="store_true", help="consider newer saved scans with matching limits")
        if op == "record":
            p.add_argument("baseline", type=int)
            p.add_argument("candidate", type=int)
            p.add_argument("worker")
            p.add_argument("--node-seconds", type=int, required=True)
            p.add_argument("--decision", choices=["accept", "reject"], required=True)
        if op == "recall":
            p.add_argument("--metric")
        if op == "tournament":
            p.add_argument("incumbent", type=int)
            p.add_argument("candidates", nargs="+", type=int)
        if op == "screen":
            p.add_argument("samples", help="JSON array of build and four paired point differences")
        if op in ("screen", "tournament"):
            p.add_argument("--courses", nargs=4, type=int, required=True)
