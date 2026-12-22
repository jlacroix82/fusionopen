"""Observation-only night planner. A shadow reservation never becomes a job."""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import config, ledger, research_lab as lab, research_study

ZONE = "America/New_York"
GAP = 180
REQUIRED = 3


def _window(now, reserve=60):
    tz = ZoneInfo(ZONE)
    local = datetime.fromtimestamp(now, tz)
    night = local.date() - timedelta(days=int(local.hour < 16))
    return _times(night, reserve)


def _times(night, reserve=60):
    start = datetime(night.year, night.month, night.day, 16, tzinfo=ZoneInfo(ZONE))
    end = start + timedelta(hours=16)
    return dict(night=night.isoformat(), start=start.timestamp(), end=end.timestamp(),
                cutoff=end.timestamp() - reserve * 60, report_at=end.timestamp() + 600)


def propose(key, hypothesis, metric, minutes, gib, score):
    if (not isinstance(key, str) or not lab.ID.fullmatch(key)
            or any(not isinstance(s, str) or not s.strip() or not s.isprintable() or len(s) > 240
                   for s in (hypothesis, metric))
            or not all(type(n) is int and a <= n <= b for n, a, b in
                       ((minutes, 1, 180), (gib, 0, 20), (score, 0, 100)))):
        raise ValueError("Use a short ID, printable hypothesis and metric, 1–180 minutes, 0–20 GiB and score 0–100")
    values = (score, minutes, gib, hypothesis, metric)
    with ledger.db(write=True) as db:
        prior = db.execute("select score,minutes,gib,hypothesis,metric from research_proposals where id=?",
                           (key,)).fetchone()
        if prior:
            if tuple(prior) != values:
                raise ValueError("Use a new ID for a revised proposal")
            return dict(id=key, added=False)
        if len(_proposals(db)) >= 20:
            raise ValueError("The proposal queue is full")
        db.execute("insert into research_proposals(id,score,minutes,gib,hypothesis,metric,created) "
                   "values(?,?,?,?,?,?,?)", (key, *values, time.time()))
    return dict(id=key, added=True)


def withdraw(key):
    with ledger.db(write=True) as db:
        if not db.execute("update research_proposals set withdrawn=1 where id=?", (key,)).rowcount:
            raise ValueError("Unknown proposal")
        db.execute("update research_reservations set state='withdrawn' where id=? and state='shadow'", (key,))
    return dict(id=key, withdrawn=True)


def _proposals(db):
    return [dict(row) for row in db.execute(
        "select id, score, minutes, gib, 'proposal' as source from research_proposals "
        "where withdrawn=0 and id not in (select id from research_reservations) order by score desc,created,id")]


def _spent(db, night):
    row = db.execute("select count(*),coalesce(sum(node_minutes),0),coalesce(sum(gib),0) "
                     "from research_reservations where night=?", (night,)).fetchone()
    return dict(reservations=row[0], node_minutes=row[1], download_gib=row[2])


def _plan(db, facts, window, now, lost):
    limits, holds = facts["limits"], facts["holds"]
    active = db.execute("select * from research_reservations where state='shadow'").fetchone()
    if active:
        reason = None
        if lost or active["fingerprint"] != facts.get("identity"):
            reason = "Monitoring or ownership changed"
        elif active["expires"] > window["cutoff"] or active["night"] != window["night"]:
            reason = "Restore window changed"
        elif (active["node_minutes"] > limits["minutes"] * 4 or active["gib"] > limits["job_gib"]
              or _spent(db, window["night"])["download_gib"] > limits["nightly_gib"]):
            reason = "Budget changed"
        if reason:
            holds.append(reason)
        if holds or now >= active["expires"]:
            db.execute("update research_reservations set state=? where id=?",
                       ("suspended" if holds else "expired", active["id"]))
        else:
            return "Reserved on paper"
    if holds:
        return "Suspended"
    if now >= window["cutoff"]:
        return "Restore window" if now < window["end"] else "Outside window"
    queue = _proposals(db)
    spent = _spent(db, window["night"])
    for item in queue:
        minutes, gib = item["minutes"], item["gib"]
        until = now + minutes * 60
        if (minutes > limits["minutes"] or until > window["cutoff"] or gib > limits["job_gib"]
                or spent["download_gib"] + gib > limits["nightly_gib"]
                or spent["node_minutes"] + 4 * minutes > limits["node_minutes"]):
            continue
        db.execute("insert into research_reservations values(?,?,?,?,?,?,'shadow',?)",
                   (item["id"], window["night"], now, until, gib, 4 * minutes, facts["identity"]))
        return "Reserved on paper"
    return "No proposal fits remaining budget or time" if queue else "Awaiting costed proposals"


def _monitor(summary, window):
    start, end = window["start"], window["end"]
    return dict(samples=summary["samples"], blocked=summary["blocked"],
                first=summary["first"], last=summary["last"], gap=summary["gap"],
                partial=summary["gap"] or summary["first"] > start + GAP,
                earlier=summary.get("earlier", summary["samples"]),
                hours=[dict(start=hour, **summary.get("hours", {}).get(str(hour), dict(samples=0, blocked=0)))
                       for hour in range(int(start), int(end), 3600)])


def _finalize(db, now):
    for row in db.execute("select * from research_nights where report is null order by night").fetchall():
        window = _times(date.fromisoformat(row["night"]))
        if now < window["report_at"]:
            continue
        summary = json.loads(row["summary"])
        complete = (summary["first"] - window["start"] <= GAP and window["end"] - summary["last"] <= GAP
                    and not summary["gap"])
        qualified = complete and not summary["holds"]
        report = dict(summary, night=row["night"], complete=complete, qualified=qualified,
                      recorded=now, **_spent(db, row["night"]))
        report.pop("hours", None)
        report["timeline"] = _monitor(summary, window)["hours"]
        report["earlier"] = summary.get("earlier", summary["samples"])
        # Never change the observation decision or delay a report if an optional link is stale.
        from . import learning
        try:
            learning.morning(db, row["night"], window["start"], window["end"])
        except (OSError, ValueError):
            report["learning_unavailable"] = True
        db.execute("update research_nights set report=?,qualified=? where night=? and report is null",
                   (ledger.dumps(report), int(qualified), row["night"]))


def _sample(db, facts, window, now):
    if now >= window["end"]:
        return
    night = window["night"]
    row = db.execute("select summary,report from research_nights where night=?", (night,)).fetchone()
    if row and row["report"]:
        return
    s = json.loads(row[0]) if row else dict(first=now, last=now, samples=0, gap=False, holds=[], blocked=0)
    s.setdefault("earlier", s["samples"])
    key = str(int(now // 3600) * 3600)
    bucket = s.setdefault("hours", {}).setdefault(key, dict(samples=0, blocked=0))
    bucket["samples"] += 1
    bucket["blocked"] += int(bool(facts["holds"]))
    s["samples"] += 1
    s["blocked"] += int(bool(facts["holds"]))
    s["gap"] |= now - s["last"] > GAP
    s["holds"] = sorted(set(s["holds"] + facts["holds"]))
    s.update(last=now, screened=facts["screened"], proposed=facts["proposed"])
    db.execute("insert into research_nights(night,summary) values(?,?) "
               "on conflict(night) do update set summary=excluded.summary", (night, ledger.dumps(s)))


def tick():
    """Called once a minute by the coordinator, sampled outside the ledger write lock."""
    options = lab.settings()
    if options is None:
        return
    now = time.time()
    facts = lab.observe(options, now)
    window = _window(now, facts["limits"]["reserve"])
    candidates = facts.pop("candidates")
    with ledger.db(write=True) as db:
        last = db.execute("select sampled from research_snapshot").fetchone()
        if last and last[0] >= now:
            return
        if options != lab.settings() or not 0 <= time.time() - now <= 30:
            facts["holds"].append("Observation changed during sampling")
        _finalize(db, now)
        facts["decision"] = _plan(db, facts, window, now, last is None or now - last[0] > GAP)
        facts.pop("identity", None)
        facts.pop("generation", None)
        facts.update(screened=len(candidates), proposed=len(_proposals(db)), window=window)
        _sample(db, facts, window, now)
        db.execute("insert or replace into research_snapshot values(1,?,?,?)",
                   (now, ledger.dumps(facts), ledger.dumps(candidates)))


def _report(db, *, owner):
    row = db.execute("select * from research_snapshot").fetchone()
    if not row:
        return dict(mode="observe", decision="Waiting for first observation", dispatch=False)
    now = time.time()
    data = json.loads(row["summary"])
    active = db.execute("select expires from research_reservations where state='shadow'").fetchone()
    stale = not 0 <= now - row["sampled"] <= GAP or (active and active[0] <= now)
    if stale:
        data["decision"] = "Observation stale"
        data["holds"].append("Refresh required")
        data["spare"] = 0
        data["watchdog"] = data["serving"] = False
    data["expires"] = active[0] if active and not stale else None
    if data["decision"] == "Reserved on paper" and not data["expires"]:
        data["decision"] = "Reservation ended"
    night = db.execute("select summary from research_nights where night=?", (data["window"]["night"],)).fetchone()
    if night:
        summary = json.loads(night[0])
        data["monitor"] = _monitor(summary, data["window"])
        data["monitor"]["cleared"] = sorted(set(summary["holds"]) - set(data["holds"]))
    reports = [json.loads(r[0]) for r in db.execute(
        "select report from research_nights where report is not null order by night desc limit 7")]
    qualified = db.execute("select count(*) from research_nights where qualified=1").fetchone()[0]
    data.update(mode="observe", dispatch=False, sampled=row["sampled"], qualified=qualified,
                required=REQUIRED, reports=reports, **_spent(db, data["window"]["night"]))
    if owner:
        queue = _proposals(db)
        data["proposed"] = len(queue)
        data["backlog"] = sorted(queue + json.loads(row["candidates"]), key=lambda v: (-v["score"], v["id"]))
        data["history"] = [dict(r) for r in db.execute(
            "select id,night,started,expires,state,node_minutes,gib from research_reservations "
            "order by started desc limit 20")]
    return data


def status(project=None):
    disabled = lab.settings() is None
    off = dict(mode="off", decision="Observation disabled", dispatch=False)
    if disabled and not project:
        return off
    with ledger.db() as db:
        db.execute("begin")
        result = off if disabled else _report(db, owner=True)
        if not project:
            row = db.execute("select project from research_sharing").fetchone()
            project = row[0] if row else None
        if project:
            cfg = config.load()
            if project in cfg.projects and (study := research_study.read(db, cfg, project)):
                result.update(study=study, study_project=project)
            from . import learning
            if summary := learning.read(db, cfg, project):
                result["learning"] = summary
        return result


def share(project):
    from . import companion
    binding = companion._binding(project) if project else None
    with ledger.db(write=True) as db:
        db.execute("delete from research_sharing")
        if project:
            db.execute("insert into research_sharing values(?,?)", (project, binding))
    return dict(shared=project)


def companion_report(db, project):
    from . import companion
    settings = lab.settings()
    if (settings and settings.get("mode") == "observe" and project
            and db.execute("select 1 from research_sharing where project=? and binding=?",
                           (project, companion._binding(project))).fetchone()):
        report = _report(db, owner=False)
        if study := research_study.read(db, config.load(), project, shared=True):
            report["study"] = study
            from . import learning
            if summary := learning.read(db, config.load(), project, shared=True):
                report["learning"] = summary
        return report


def detail(key):
    with ledger.db() as db:
        row = db.execute("select * from research_proposals where id=?", (key,)).fetchone()
        if not row:
            raise ValueError("Unknown proposal")
        return dict(row)


def _run(args):
    if args.op == "propose":
        result = propose(args.id, args.hypothesis, args.metric, args.minutes, args.download_gib, args.score)
    elif args.op == "verify":
        result = research_study.verify(args.project, args.path)
    elif args.op == "unfollow":
        from . import research_source
        result = research_source.unfollow(args.project)
    elif args.op == "findings":
        result = research_study.findings(args.project)
    elif args.op == "show":
        result = detail(args.id)
    elif args.op in ("share", "unshare"):
        result = share(args.project if args.op == "share" else None)
    elif args.op == "withdraw":
        result = withdraw(args.id)
    else:
        if args.op == "observe":
            tick()
        result = status(getattr(args, "project", None))
    print(ledger.dumps(result))


def commands(sub):
    parser = sub.add_parser("research", help="inspect the research backlog and observation-only night plan")
    actions = parser.add_subparsers(dest="op", required=True)
    for op in ("status", "observe", "propose", "withdraw", "show", "share", "unshare", "findings", "verify", "unfollow"):
        cmd = actions.add_parser(op)
        cmd.set_defaults(fn=_run)
        if op == "status":
            cmd.add_argument("--project")
        if op in ("verify", "findings", "unfollow"):
            cmd.add_argument("project")
        if op == "verify":
            cmd.add_argument("path")
        if op == "share":
            cmd.add_argument("project", help="publish fleet summary to this project's usage readers")
        if op in ("propose", "withdraw", "show"):
            cmd.add_argument("id")
        if op == "propose":
            cmd.add_argument("--hypothesis", required=True)
            cmd.add_argument("--metric", required=True)
            for flag in ("minutes", "download-gib", "score"):
                cmd.add_argument("--" + flag, required=True, type=int)
