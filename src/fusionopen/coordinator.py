"""Durable local dispatch. The transaction owns the claim, not the calling chat."""
from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from dataclasses import asdict

from . import audit, cluster, config, engine, fleet, hardware, ledger
from .orchestrator import PATTERNS, Plan, make_plan

STALE = 90
ACTIVE = ("running", "uncertain", "deciding")
PUBLIC = """j.id, j.project, j.task, j.priority, j.created, j.objective, j.step, j.state,
            j.note, j.heartbeat, j.revision, j.plan, r.status, r.branch, r.winner,
            coalesce(d.lane,'interactive') lane, d.claimed, d.tokens, d.verified"""


def fingerprint(cfg, project, workers):
    """Keep passwords, environment values and command lines out of the queue."""
    allowed = cfg.enabled_workers(project)
    if not workers or any(n not in allowed for n in workers):
        raise ValueError("worker missing, disabled or outside project permissions")
    providers = {allowed[n].provider for n in workers if allowed[n].provider}

    def spec(w):
        if issue := hardware.local_issue(w):
            raise ValueError(f"worker {w.name}: {issue}")
        data = asdict(w)
        if w.requires is None:
            data.pop("requires")
        if not w.pool:  # Preserve already-approved 0.5 routes.
            data.pop("pool")
            data.pop("units")
        return data

    record = [asdict(project) if project else None, [spec(allowed[n]) for n in workers],
              {k: cfg.providers.get(k) for k in providers}, cfg.judge, cfg.raw.get("safety"),
              cfg.raw.get("auto_merge")]
    return hashlib.sha256(json.dumps(record, sort_keys=True, default=str).encode()).hexdigest()


def _public(row):
    j = dict(row)
    j["plan"] = json.loads(j["plan"])
    if j["state"] == "running" and j["heartbeat"] < time.time() - STALE:
        j["state"] = "uncertain"
    return j


def get(job_id):
    with ledger.db() as con:
        row = con.execute(f"select {PUBLIC} from jobs j left join dispatch d on j.id=d.job left join runs r on r.id=j.id where j.id=?",
                          (job_id,)).fetchone()
        if not row:
            raise ValueError("unknown job")
        job = _public(row)
        _annotate(con, [job])
        return job


def snapshot():
    with ledger.db() as con:
        rows = con.execute(f"""select {PUBLIC} from jobs j left join dispatch d on j.id=d.job left join runs r on r.id=j.id
            where j.state not in ('done','retired','cancelled') or r.status in ('ready','blocked') or j.id in
            (select id from jobs order by created desc limit 30)
            order by j.state in ('done','retired','cancelled'), j.priority desc, j.created desc""")
        jobs = [_public(r) for r in rows]
        _annotate(con, jobs)
        return {"jobs": jobs, "paused": _paused(con), "last_hour": cluster.metrics(con)}


def _annotate(con, jobs):
    waiting = {row["id"]: reason for row, _, reason in _candidates(con)}
    paused = _paused(con)
    for j in jobs:
        if j["state"] == "queued":
            j["waiting_for"] = "Dispatch paused" if paused else waiting.get(j["id"], "Objective paused")


def _paused(con):
    return bool(con.execute("select 1 from kv where k='dispatch_paused' and v='1'").fetchone())


def pause(hold: bool):
    if type(hold) is not bool:
        raise ValueError("paused must be a boolean")
    ledger.kv_set("dispatch_paused", "1" if hold else "0")
    audit.log("dispatch_paused" if hold else "dispatch_resumed")


def enqueue(con, project, plan, task, scope, *, key=None, priority=0, objective=None, step=None,
            base=None, parent=None, schedule=None, lane="interactive", cfg=None):
    rid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:12]
    con.execute("""insert into jobs
        (id,request_key,project,workspace,task,plan,scope,priority,objective,step,base,parent,
         schedule,state,created) values(?,?,?,?,?,?,?,?,?,?,?,?,?,'queued',?)""",
        (rid, key, project.name if project else None, str(project.path.resolve()) if project else None,
         task, json.dumps(asdict(plan)), scope, priority, objective, step, base, parent, schedule, time.time()))
    if schedule or (objective and con.execute(
            "select 1 from objectives where id=? and mode in ('batch','director')", (objective,)).fetchone()):
        lane = "batch"
    cluster.register(con, cfg or config.load(), rid, plan, lane)
    return rid


def _existing(con, key, request_hash):
    if not key:
        return None
    row = con.execute("select id,request_hash from jobs where request_key=?", (key,)).fetchone()
    if row and row["request_hash"] != request_hash:
        raise ValueError("request key already used for a different job")
    return row["id"] if row else None


def request(cfg, task, project=None, *, workers=None, effort=None, pattern=None, orchestrator=None,
            key=None, priority=0, lane="interactive"):
    """Look up the caller's intent before re-planning. A retry can outlive a worker or a model."""
    payload = [task, project, workers, effort, pattern, orchestrator, priority]
    if lane != "interactive":
        payload.append(lane)
    digest = hashlib.sha256(json.dumps(payload).encode()).hexdigest()
    if key is not None and (not isinstance(key, str) or not key.strip() or len(key) > 200):
        raise ValueError("invalid request key")
    if key:
        with ledger.db() as con:
            if rid := _existing(con, key, digest):
                return rid
    if project and project not in cfg.projects:
        raise ValueError(f"unknown project {project}")
    proj = cfg.projects.get(project)
    plan = make_plan(cfg, task, proj, effort=effort, pattern=pattern, workers=workers, orchestrator=orchestrator)
    return submit(cfg, plan, proj, task, key=key, priority=priority, request_hash=digest, lane=lane)


def submit(cfg, plan, project, task, *, key=None, priority=0, occurrence=None, request_hash=None, lane="interactive"):
    """Submit once. Key reuse with a different payload is an error."""
    if lane not in ("interactive", "batch"):
        raise ValueError("choose the interactive or batch lane")
    if not task.strip() or type(priority) is not int or not -10 <= priority <= 10 or plan.pattern not in PATTERNS:
        raise ValueError("invalid task, priority (-10..10) or pattern")
    if plan.kind == "code" and not project:
        raise ValueError("code tasks need a project")
    if key is not None and (not isinstance(key, str) or not key.strip() or len(key) > 200):
        raise ValueError("invalid request key")
    scope = fingerprint(cfg, project, plan.workers)
    with ledger.db(write=True) as con:
        if key and not request_hash:
            payload = [task, project.name if project else None, asdict(plan), priority]
            if lane != "interactive":
                payload.append(lane)
            request_hash = hashlib.sha256(json.dumps(payload).encode()).hexdigest()
        if rid := _existing(con, key, request_hash):
            return rid
        if occurrence:
            if not con.execute("insert or ignore into occurrences(schedule,minute) values (?,?)",
                               occurrence).rowcount:
                return None
            if con.execute("""select 1 from jobs where schedule=? and state in
                              ('queued','running','uncertain','deciding')""", (occurrence[0],)).fetchone():
                return None
        rid = enqueue(con, project, plan, task, scope, key=key, priority=priority,
                      schedule=occurrence[0] if occurrence else None, lane=lane, cfg=cfg)
        if key:
            con.execute("update jobs set request_hash=? where id=?", (request_hash, rid))
        if occurrence:
            con.execute("update occurrences set job=? where schedule=? and minute=?", (rid, *occurrence))
    audit.log("queued", run_id=rid, priority=priority)
    return rid


def _expire(con):
    con.execute("update jobs set state='uncertain' where state='running' and heartbeat<?",
                (time.time() - STALE,))


def restore_checkpoint(con, job):
    """A failed optional step must not displace the last tested candidate."""
    rule = ledger.rule(con, job["id"])
    if not rule:
        return False
    if not con.execute("""update runs set status='ready' where id=? and status='checkpoint'
                        and id in (select id from jobs where objective=? and revision=? and state='done')""",
                       (rule["predecessor"], job["objective"], job["parent"])).rowcount:
        return False
    if rule["kind"] == "generated":
        oid = job["objective"]
        steps = json.loads(con.execute("select steps from objectives where id=?", (oid,)).fetchone()[0])
        con.execute("update objectives set steps=? where id=?", (json.dumps(steps[:job["step"]]), oid))
    return True


def _expire_windows(con):
    now = time.time()
    rows = con.execute("""select j.*,c.initial,c.deadline from jobs j join continuations c on c.objective=j.objective
                         left join milestone_rules m on m.job=j.id
                         where j.state='queued' and c.state='active' and
                         (c.deadline<=? or (j.step>=c.initial and m.job is null
                            and json_extract(j.plan,'$.pattern')!='direction'))""", (now,)).fetchall()
    for j in rows:
        oid = j["objective"]
        reason = "time limit" if j["deadline"] <= now else "owner file approval required"
        con.execute("update jobs set state='cancelled',note=? where id=?", (reason, j["id"]))
        con.execute("update continuations set state='stopped',reason=? where objective=?", (reason, oid))
        if j["step"] >= j["initial"]:
            # A generated step whose approval window elapsed must not become a normal milestone.
            steps = json.loads(con.execute("select steps from objectives where id=?", (oid,)).fetchone()[0])
            con.execute("update objectives set steps=? where id=?", (json.dumps(steps[:j["step"]]), oid))
        if j["step"]:
            con.execute("""update runs set status='ready' where status='checkpoint' and id in
                           (select id from jobs where objective=? and step=? and revision=?)""",
                        (oid, j["step"]-1, j["parent"]))
        con.execute("update objectives set state=? where id=?", ("review" if j["step"] else "draft", oid))


def _candidates(con, job_id=None, *, pooled_only=False):
    """Rank eligible projects and explain why any other assignments must wait."""
    from . import swarm
    needs = cluster.requests(con)
    pools = {p["name"]: p for p in fleet.pools(con)} if needs else {}
    exclusive, shared, paths = set(), set(), {}
    for r in con.execute("""select workspace,plan,d.shared,s.studio from jobs j left join dispatch d on d.job=j.id
                            left join studio_jobs s on s.job=j.id
                            where j.state in (?,?,?)""", ACTIVE):
        (shared if r["shared"] else exclusive).update(json.loads(r["plan"])["workers"])
        if r["workspace"] and not r["shared"]:
            paths.setdefault(r["workspace"], set()).add(r["studio"])
    cooling = {r[0] for r in con.execute("select worker from cooldowns where until>?", (time.time(),))}
    rows = con.execute("""with turns as (
        select project, max(d.claimed) last_turn,
               sum(j.state in ('running','uncertain','deciding')) active
        from dispatch d join jobs j on j.id=d.job where d.claimed is not null group by project
        )
        select j.*, coalesce(d.lane,'interactive') lane, d.shared, s.studio, b.state board_state, b.deadline
        from jobs j left join objectives o on o.id=j.objective
        left join studio_jobs s on s.job=j.id left join studios b on b.id=s.studio
        left join dispatch d on d.job=j.id left join turns t on t.project is j.project
        where j.state='queued' and (? is null or j.id=?)
        and (j.objective is null or (o.paused=0 and o.state in ('active','planning')))
        order by lane='batch', j.priority desc, coalesce(t.active,0), coalesce(t.last_turn,0),
                 j.created,j.rowid""", (job_id, job_id))
    for row in rows:
        allocation = needs.get(row["id"], {})
        if pooled_only and not allocation:
            continue
        plan = Plan(**json.loads(row["plan"]))
        reason = ""
        holders = paths.get(row["workspace"])
        if plan.pattern == "swarm" and not swarm.eligible(con, row["id"]):
            reason = "Proposal round paused, expired or waiting for another wave"
        elif row["studio"] and (row["board_state"] != "running" or row["deadline"] <= time.time()):
            reason = "Studio paused or expired"
        elif not row["shared"] and holders and not (row["studio"] and holders == {row["studio"]}):
            reason = "Checkout busy"
        elif cooling.intersection(plan.workers):
            reason = "Worker cooling down"
        elif exclusive.intersection(plan.workers) or (not row["shared"] and shared.intersection(plan.workers)):
            reason = "Worker busy"
        else:
            reason = cluster.blocked(pools, allocation, row["lane"])
        yield dict(row) | {"pooled": bool(allocation)}, plan, reason


def claim(job_id=None, *, pooled_only=False):
    """Serialize across processes. An overdue heartbeat still holds every reservation."""
    from . import studio
    with ledger.db(write=True) as con:
        _expire(con)
        _expire_windows(con)
        studio.expire(con)
        from . import swarm
        swarm.expire(con)
        if _paused(con):
            return None
        for row, plan, reason in _candidates(con, job_id, pooled_only=pooled_only):
            if reason:
                continue
            token, now = uuid.uuid4().hex, time.time()
            con.execute("update dispatch set claimed=? where job=?", (now, row["id"]))
            con.execute("update jobs set state='running',owner=?,heartbeat=? where id=?",
                        (token, now, row["id"]))
            con.execute("""insert into runs
                (id,project,task,effort,pattern,orchestrator,status,created)
                values(?,?,?,?,?,?,'running',?)""", (row["id"], row["project"] or "-", row["task"],
                                                    plan.effort, plan.pattern, plan.orchestrator, now))
            if row["studio"]:
                studio.claimed(con, row["id"])
            return dict(row) | {"owner": token, "plan": plan}
    return None


def _pulse(job, stop):
    while not stop.wait(STALE / 4):
        with ledger.db(write=True) as con:
            if not con.execute("""update jobs set heartbeat=?, state='running'
                    where id=? and owner=? and state in ('running','uncertain')""",
                    (time.time(), job["id"], job["owner"])).rowcount:
                return


def retire(job_id):
    """Operator has confirmed the original process stopped. Do not automatically replay it."""
    with ledger.db(write=True) as con:
        _expire(con)
        job = con.execute("select * from jobs where id=?", (job_id,)).fetchone()
        interrupted_decision = job and job["state"] == "deciding" and job["heartbeat"] < time.time() - STALE
        if not job or (job["state"] != "uncertain" and not interrupted_decision):
            raise ValueError("only an uncertain assignment can be retired")
        con.execute("update jobs set state='retired',owner=null,note='Stopped by operator' where id=?", (job_id,))
        con.execute("update runs set status='interrupted',finished=? where id=?", (time.time(), job_id))
        _hold(con, job)
    audit.log("assignment_retired", run_id=job_id)


def _hold(con, job):
    from . import studio
    studio.interrupt(con, job["id"])
    from . import swarm
    swarm.interrupt(con, job["id"])
    con.execute("update continuations set state='stopped',reason='assignment held' where objective=? and state='active'",
                (job["objective"],))
    state = "complete" if job["step"] is None else "attention"
    if restore_checkpoint(con, job):
        state = "review"
    con.execute("update objectives set state=? where id=?", (state, job["objective"]))


def cancel(job_id):
    with ledger.db(write=True) as con:
        row = con.execute("select * from jobs where id=? and state='queued'", (job_id,)).fetchone()
        if not row:
            raise ValueError("only queued work can be cancelled")
        con.execute("update jobs set state='cancelled' where id=?", (job_id,))
        _hold(con, row)
    audit.log("cancelled", run_id=job_id)


def perform(job):
    from . import objectives
    rid, plan = job["id"], job["plan"]
    with ledger.db() as con:
        if not con.execute("select 1 from jobs where id=? and state='running' and owner=?",
                           (rid, job["owner"])).fetchone():
            raise RuntimeError("assignment no longer active")
    stop = threading.Event()
    pulse = threading.Thread(target=_pulse, args=(job, stop), daemon=True)
    pulse.start()
    try:
        try:
            cfg = config.load()
            project = cfg.projects[job["project"]] if job["project"] else None
            if fingerprint(cfg, project, plan.workers) != job["scope"]:
                raise ValueError("configuration changed since submission, review the route and resubmit")
            from . import execution
            execution.begin(rid, project, plan)
            if plan.pattern == "proposal":
                return objectives.suggest(cfg, job)
            if plan.pattern == "direction":
                from . import director
                return director.opening(cfg, project, job)
            if plan.pattern == "swarm":
                from . import swarm
                return swarm.execute(cfg, job)
            if plan.pattern == "visual":
                from . import visual
                return visual.execute(cfg, job)
            if plan.pattern == "studio":
                from . import studio_work
                return studio_work.execute(cfg, project, job)
            if job["objective"]:
                return objectives.execute(cfg, project, job)
            outcome = engine.execute(cfg, plan, project, job["task"], rid=rid)
        except Exception as exc:
            outcome = engine._fail(rid, f"{type(exc).__name__}: {exc}")
        with ledger.db(write=True) as con:
            if con.execute("""update jobs set state='done',owner=null,note=?
                            where id=? and owner=?""", (outcome.summary[:300], rid, job["owner"])).rowcount:
                if job["objective"] or plan.pattern in ("studio", "swarm"):
                    _hold(con, job)
        return outcome
    finally:
        stop.set()
        pulse.join()


def run_now(cfg, plan, project, task, *, lane="interactive"):
    rid = submit(cfg, plan, project, task, lane=lane)
    job = claim(rid)
    if job:
        return perform(job)
    # Another local runner may already own this exact ID.
    while (row := get(rid))["state"] == "running":
        time.sleep(.25)
    if row["state"] == "done":
        run = ledger.get_run(rid)
        return engine.Outcome(rid, run["status"], run["winner"], run["branch"], run["summary"])
    return engine.Outcome(rid, row["state"], None, None, f"Use fo queue to inspect {rid}. "
                          "Pending work needs fo coordinator or fo serve.")


class Runner(threading.Thread):
    """One poller per service. Concurrent services coordinate via the same database."""

    def __init__(self, slots=2):
        super().__init__(daemon=True)
        self.slots = slots
        self.stop_event = threading.Event()

    def run(self):
        from . import briefing, research, research_source
        refresher = None
        active = []
        next_digest = 0
        while not self.stop_event.is_set():
            active = [(t, pooled) for t, pooled in active if t.is_alive()]
            try:
                while len(active) < 128 + self.slots:
                    ordinary = sum(not pooled for _, pooled in active)
                    job = claim(pooled_only=ordinary >= self.slots)
                    if not job:
                        break
                    t = threading.Thread(target=perform, args=(job,), daemon=True)
                    t.start()
                    active.append((t, job["pooled"]))
            except Exception as exc:
                audit.log("dispatch_error", error=str(exc))
            if time.monotonic() >= next_digest:
                next_digest = time.monotonic() + 60
                try:
                    briefing.daily()
                except Exception as exc:
                    audit.log("briefing_error", error=type(exc).__name__)
                try:
                    research.tick()
                except Exception as exc:
                    audit.log("research_error", error=type(exc).__name__)
                if refresher is None or not refresher.is_alive():
                    refresher = threading.Thread(target=research_source.background, daemon=True)
                    refresher.start()
            self.stop_event.wait(1)
