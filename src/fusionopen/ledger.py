"""SQLite ledger: every run and attempt, plus cooldowns for exhausted workers."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from functools import cache

from .config import home

SCHEMA = """
create table if not exists runs (
  id text primary key, project text, task text, effort text, pattern text,
  orchestrator text, status text, winner text, branch text, workdir text,
  summary text, created real, finished real
);
create table if not exists attempts (
  id integer primary key autoincrement, run_id text, worker text, role text,
  ok integer, rate_limited integer, verdict text, output text, started real, finished real
);
create table if not exists cooldowns (worker text primary key, until real, reason text);
create table if not exists kv (k text primary key, v text);
create table if not exists objectives (
  id text primary key, request_key text unique, goal text not null, criteria text not null,
  project text not null, steps text not null, cursor integer default 0,
  mode text not null, budget integer not null, priority integer not null,
  lead text not null, partner text, reviewer text, planner text, scope text not null,
  state text not null, paused integer default 0, proposal text, created real not null
);
create table if not exists jobs (
  id text primary key, request_key text unique, request_hash text, project text, workspace text,
  task text not null, plan text not null, scope text not null, priority integer not null,
  objective text references objectives(id), step integer, base text, parent text,
  schedule text, state text not null, owner text, heartbeat real, created real not null,
  revision text, note text
);
create index if not exists job_dispatch on jobs(state, priority desc, created);
create index if not exists job_progress on jobs(objective, step);
create index if not exists job_recent on jobs(created desc);
create table if not exists checks (
  id integer primary key, run_id text not null, worker text not null, revision text not null,
  passed integer not null, detail text not null, created real not null
);
create table if not exists resources (
  id text primary key, name text not null collate nocase unique,
  roles text not null, parent text, notes text not null
);
create index if not exists check_run on checks(run_id, id);
create table if not exists occurrences (
  schedule text not null, minute text not null, job text,
  primary key (schedule, minute)
);
create table if not exists devices (
  id text primary key, name text not null, project text not null, capabilities text not null,
  secret_hash text unique not null, code_hash text, created real not null, last_seen real,
  state text not null, verified real
);
create table if not exists project_notes (
  id text primary key, project text not null, summary text not null, technical text not null,
  source text not null, author text not null, state text not null, created real not null
);
create index if not exists project_memory on project_notes(project,state,created desc);
create table if not exists handoffs (
  id text primary key, request_key text unique, request_hash text, project text not null, objective text,
  capability text not null, need text not null, criteria text not null, revision text,
  target text, resume_device text, parent text, depth integer not null default 0,
  state text not null, created real not null, updated real not null,
  turn text, question text, answer text, evidence text, context text
);
create index if not exists handoff_queue on handoffs(project,state,created);
create table if not exists remote_turns (
  id text primary key, request text not null, device text not null, lease_hash text not null,
  state text not null, reserved real not null, launched real, seen real not null, finished real,
  receipt text, report text
);
create index if not exists remote_slots on remote_turns(device,state);
create table if not exists team_events (
  seq integer primary key autoincrement, project text not null, subject text not null,
  kind text not null, created real not null
);
create table if not exists device_specs (device text primary key, spec text not null);
create table if not exists hardware_profiles (
  device text primary key, station text unique collate nocase, data text not null
);
create table if not exists device_registry (
  id text primary key, revision integer not null, name text not null, kind text not null,
  roles text not null, location text not null, features text not null, notes text not null,
  access text not null, limits text not null
);
create table if not exists device_signals (
  device text primary key, received real not null, source text not null, sample text not null
);
create table if not exists edge_invites (
  digest text primary key, id text unique not null, project text not null, capabilities text not null,
  endpoint text not null, expires integer not null
);
create table if not exists edge_profiles (
  device text primary key, benchmark text, measured real, sleeping integer not null default 1, next_wake real
);
create table if not exists handoff_specs (request text primary key, spec text not null);
create table if not exists pools (
  name text primary key, capacity integer not null, reserved integer not null
);
create table if not exists cluster_limits (
  name text primary key, day integer not null, night integer not null,
  night_start integer not null, night_end integer not null, interactive integer not null,
  ttl integer not null
);
create table if not exists cluster_reports (
  name text primary key, available integer not null, observed real not null
);
create table if not exists inference_signals (
  pool text primary key, engine text not null, observed real not null, counters text not null, metrics text not null
);
create table if not exists inference_settings (
  project text primary key, binding text not null, settings text not null
);
create table if not exists inference_replays (
  project text primary key, binding text not null, worker text not null, route text not null,
  recorded real not null, summary text not null
);
create table if not exists inference_calls (
  attempt integer primary key, binding text not null, route text not null
);
create index if not exists inference_history on inference_calls(binding,route,attempt);
create table if not exists dispatch (
  job text primary key, lane text not null, shared integer not null,
  claimed real, verified integer default 0, tokens integer, calls integer default 0
);
create table if not exists allocations (
  job text not null, pool text not null, units integer not null, primary key(job,pool)
);
create index if not exists dispatch_time on dispatch(claimed);
create index if not exists finished_time on runs(finished);
create table if not exists artifacts (
  id text primary key, project text not null, kind text not null, name text not null,
  digest text not null, size integer not null, revision text, request text, turn text, created real not null
);
create index if not exists artifact_project on artifacts(project,created desc);
create unique index if not exists turn_output on artifacts(turn) where turn is not null;
create table if not exists continuations (
  objective text primary key, deadline real not null, initial integer not null,
  maximum integer not null, state text not null, reason text not null
);
create table if not exists followup_files (
  objective text primary key, files text not null
);
create table if not exists milestone_rules (
  job text primary key, kind text not null, files text not null, predecessor text not null,
  correction text, changed text
);
create table if not exists briefings (day text primary key, created real not null, report text not null);
create table if not exists director_sessions (
  objective text primary key, visual integer not null, observation text
);
create table if not exists director_reviews (
  seq integer primary key autoincrement, objective text not null, job text unique not null,
  revision text not null, worker text not null, model text, evidence text not null,
  decision text not null, disposition text not null, created real not null
);
create index if not exists director_history on director_reviews(objective,seq);
create table if not exists experiments (
  name text primary key, folder text not null, format text not null, frames integer not null
);
create table if not exists quality_reports (
  id text primary key, experiment text not null, created real not null, report text not null
);
create index if not exists quality_history on quality_reports(experiment,created desc);
create table if not exists studio_gates (
  board text primary key, report text not null, rules text not null
);
create table if not exists review_sources (
  objective text primary key, experiment text not null, baseline integer not null,
  candidate integer not null, comparison text not null, challenged text
);
create table if not exists studios (
  id text primary key, project text not null, goal text not null, criteria text not null,
  files text not null, editors text not null, reviewer text not null, scout text, scope text not null,
  base text not null, head text not null, state text not null, reason text not null, created real not null,
  budget integer not null, capacity integer not null, width integer not null, minutes integer not null,
  deadline real, discovered integer default 0, scout_done integer default 0, memory text not null
);
create table if not exists studio_items (
  id text primary key, studio text not null, task text not null, files text not null,
  requires text not null, contest text, state text not null, author text, candidate text,
  integrated text, reason text not null default ''
);
create index if not exists studio_backlog on studio_items(studio,state);
create table if not exists studio_jobs (
  job text primary key, studio text not null, item text, role text not null, worker text not null
);
create index if not exists studio_work on studio_jobs(studio,role);
create table if not exists studio_events (
  seq integer primary key, studio text not null, at real not null, kind text not null,
  item text, job text, target text, detail text not null
);
create table if not exists swarms (
  board text primary key, worker text not null, scope text not null, revision text not null,
  state text not null, minutes integer not null, deadline real, created real not null
);
create table if not exists collaborations (
  board text primary key, tester text not null, tester_scope text not null,
  max_tokens integer not null, parallel integer not null, width integer not null,
  wave integer not null default 0, stop text
);
create table if not exists studio_test_authors (
  item text primary key, worker text not null
);
create table if not exists collaboration_steps (
  board text not null, slot integer not null, worker text not null, phase text not null,
  wave integer, outcome text, tokens integer, primary key(board,slot)
);
create table if not exists briefs (
  board text not null, slot integer not null, item text not null, subject text not null,
  role text not null, task text not null, prefix text not null, job text unique,
  answer text, selected integer not null default 0, primary key(board,slot)
);
create table if not exists studio_meter (
  job text primary key, elapsed_ms integer, input_tokens integer, cached_tokens integer, output_tokens integer
);
create table if not exists studio_files (
  board text not null, artifact text not null, revision text not null, label text not null,
  primary key(board,artifact)
);
create table if not exists studio_pairs (
  id text primary key, board text not null, before_id text not null, after_id text not null,
  protocol text not null, decision text, note text
);
create table if not exists studio_saves (
  id text primary key, board text not null, revision text not null, manifest text not null,
  bundle text not null, created real not null
);
create index if not exists studio_log on studio_events(studio,seq);
create table if not exists desktops (
  name text primary key, project text not null, endpoint text not null unique, ca text not null,
  token_file text not null, button text, enabled integer not null default 1,
  board text, lease text, expires real, busy text, last_seen real
);
create table if not exists visual_sets (
  id text primary key, board text not null, revision text not null, replay text not null,
  camera text not null, origin text not null, frames text not null, created real not null
);
create index if not exists visual_board on visual_sets(board,created);
create table if not exists visual_checks (
  pair text primary key, board text not null, baseline text not null, candidate text not null,
  cue integer not null, metrics text not null, question text not null,
  unique(board,baseline,candidate,cue)
);
create table if not exists visual_reviews (
  job text primary key, pair text not null, worker text not null, answer text
);
create table if not exists gpu_stations (
  name text primary key collate nocase, board text not null, revision text not null,
  preset text not null, source text not null, enabled integer not null default 1,
  session text, seen real, measured real, benchmark text
);
create table if not exists gpu_runs (
  id text primary key, station text not null collate nocase, board text not null,
  revision text not null, kind text not null, state text not null, created real not null,
  started real, finished real, target integer, result text, detail text
);
create unique index if not exists one_gpu_run on gpu_runs(station) where state in ('queued','running');
create index if not exists gpu_by_board on gpu_runs(board,created);
create index if not exists attempt_window on attempts(finished);
create index if not exists attempt_run on attempts(run_id);
create table if not exists attempt_usage (
  attempt integer primary key, model text, provider text, input_tokens integer, cached_tokens integer,
  output_tokens integer, total_tokens integer
);
create table if not exists specialists (
  id text primary key, project text not null, name text not null collate nocase, worker text not null,
  kind text not null, instructions text not null, scope text not null, unique(project,name)
);
create table if not exists item_decisions (
  id text primary key, board text not null, item text not null unique, question text not null,
  options text not null, opened real not null, answer text, closed real, actor text
);
create index if not exists item_questions on item_decisions(board,closed);
create table if not exists specialist_turns (
  id integer primary key, profile text not null, audience text not null, nonce text not null,
  job text unique not null, prompt text not null, created real not null, epoch integer not null,
  unique(profile,audience,nonce)
);
create table if not exists specialist_sessions (
  profile text not null, audience text not null, epoch integer not null default 1,
  paused integer not null default 0, primary key(profile,audience)
);
create table if not exists companion_keys (
  id text primary key, project text not null, binding text not null, label text not null, client text not null,
  scopes text not null, digest text not null unique, created integer not null, expires integer not null,
  revoked integer
);
create table if not exists companion_sessions (
  digest text primary key, grant_id text not null, expires integer not null
);
create table if not exists companion_media (
  id text primary key, project text not null, artifact text unique not null, title text not null,
  mime text not null, digest text not null, created real not null
);
create table if not exists companion_targets (
  grant_id text primary key, board text, plan text, profile text
);
create table if not exists companion_notes (
  id text primary key, project text not null, binding text not null, author text not null,
  nonce text not null, created real not null, message text not null, anchor text,
  reply text, answered real, target text, unique(author,nonce)
);
create index if not exists notes_project on companion_notes(project,created);
create table if not exists research_sources (
  project text primary key, binding text not null, worker text not null, route text not null,
  path text not null, slots integer not null, waves integer not null, prefix text not null,
  stamp text not null, state text not null, checked real not null
);
create table if not exists research_studies (
  project text not null, binding text not null, worker text not null, route text not null,
  digest text not null, recorded real not null, summary text not null,
  primary key(project, binding, worker, route, digest)
);
create table if not exists learning_projects (
  project text primary key, binding text not null, source text not null, report text not null,
  contract text not null, data text not null, checksum text not null, shared integer not null, updated real not null,
  follow integer not null, checked real, state text not null
);
create table if not exists learning_nights (
  night text not null, binding text not null, source text not null, contract text not null,
  summary text not null, primary key(night,binding,source,contract)
);
create table if not exists learning_reviews (
  binding text not null, source text not null, contract text not null, candidate text not null,
  baseline text not null, report text not null, worker text not null, model text not null,
  route text not null, accepted integer not null, node_seconds integer not null, recorded real not null,
  primary key(binding,source,contract,candidate)
);
create table if not exists research_proposals (
  id text primary key, score integer not null, minutes integer not null, gib integer not null,
  hypothesis text not null, metric text not null, created real not null, withdrawn integer default 0
);
create table if not exists research_reservations (
  id text primary key references research_proposals(id), night text not null,
  started real not null, expires real not null, gib integer not null, node_minutes integer not null,
  state text not null, fingerprint text not null
);
create unique index if not exists one_shadow on research_reservations(state) where state='shadow';
create table if not exists research_nights (
  night text primary key, summary text not null, report text, qualified integer default 0
);
create table if not exists research_sharing (
  project text primary key, binding text not null
);
create table if not exists research_snapshot (
  id integer primary key check(id=1), sampled real not null, summary text not null, candidates text not null
);
create table if not exists companion_log (
  seq integer primary key, project text not null, subject text not null, action text not null,
  target text, created real not null
);
create table if not exists trace_runs (
  run_id text primary key, binding text not null, contract text not null
);
create table if not exists trace_events (
  seq integer primary key, run_id text not null, at real not null, kind text not null,
  state text, facts text
);
create index if not exists trace_by_run on trace_events(run_id,seq);
create index if not exists trace_by_project on runs(project,created);
create trigger if not exists trace_transition after update of status on runs
when new.status != old.status and exists(select 1 from trace_runs where run_id=new.id)
begin
  insert into trace_events(run_id,at,kind,state)
  values(new.id,(julianday('now')-2440587.5)*86400,'status',new.status);
end;
"""


def _objects(con):
    return frozenset((r[0], r[1]) for r in con.execute(
        "select type,name from sqlite_master where name not glob 'sqlite_*'"))


@cache
def _required_objects():
    # Derive the manifest from the actual DDL so new tables, indexes and
    # triggers participate automatically, including on partial upgrades.
    with closing(sqlite3.connect(":memory:")) as template:
        template.executescript(SCHEMA)
        return _objects(template)


@contextmanager
def db(*, write: bool = False):
    folder = home()
    folder.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(folder / "ledger.sqlite", timeout=30)
    con.row_factory = sqlite3.Row
    try:
        # Never run DDL on ordinary reads. Concurrent first opens can all
        # observe a missing table, so serialize the entire idempotent script
        # across processes and publish it in one transaction.
        if not _required_objects() <= _objects(con):
            con.executescript("begin immediate;\n" + SCHEMA + "\ncommit;")
        if write:
            con.execute("begin immediate")
        yield con
        con.commit()
    finally:
        con.close()


def new_run(project: str, task: str, effort: str, pattern: str, orchestrator: str) -> str:
    with db() as con:
        # Match queued job IDs. Let the primary key arbitrate concurrent writers.
        for _ in range(4):
            rid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:12]
            inserted = con.execute(
                """insert into runs (id, project, task, effort, pattern, orchestrator, status, created)
                   values (?,?,?,?,?,?,?,?) on conflict(id) do nothing""",
                (rid, project, task, effort, pattern, orchestrator, "running", time.time()))
            if inserted.rowcount:
                return rid
    raise RuntimeError("could not allocate a unique run ID")


def update_run(rid: str, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    with db() as con:
        con.execute(f"update runs set {cols} where id = ? and not exists "
                    "(select 1 from jobs where id = ? and state = 'retired')", (*fields.values(), rid, rid))


def token_counts(usage):
    usage = usage if isinstance(usage, dict) else {}

    def valid(value):
        return value if type(value) is int and 0 <= value <= 10**12 else None

    incoming = valid(usage.get("prompt_tokens", usage.get("input_tokens")))
    outgoing = valid(usage.get("completion_tokens", usage.get("output_tokens")))
    detail = usage.get("prompt_tokens_details", usage.get("input_tokens_details"))
    cached = valid(detail.get("cached_tokens")) if isinstance(detail, dict) else None
    if incoming is None or (cached is not None and cached > incoming):
        cached = None
    total = valid(usage.get("total_tokens"))
    if total is None and incoming is not None and outgoing is not None:
        total = valid(incoming + outgoing)
    return incoming, cached, outgoing, total


def add_attempt(rid: str, worker: str, role: str, ok: bool, rate_limited: bool,
                verdict: str | None, output: str, started: float, *, route=None, usage=None, cfg=None,
                observation=None) -> None:
    with db() as con:
        cur = con.execute("""insert into attempts
            (run_id, worker, role, ok, rate_limited, verdict, output, started, finished)
            values (?,?,?,?,?,?,?,?,?)""",
            (rid, worker, role, int(ok), int(rate_limited), verdict, output[-20000:], started, time.time()))
        if route is not None:
            counts = token_counts(usage)
            con.execute("insert into attempt_usage values(?,?,?,?,?,?,?)",
                        (cur.lastrowid, route.model, route.provider or route.preset, *counts))
            if cfg is not None and route.type == "api":
                from .inference import binding, identity
                row = con.execute("select project from runs where id=?", (rid,)).fetchone()
                project = cfg.projects.get(row["project"]) if row else None
                if project:
                    con.execute("insert into inference_calls values(?,?,?)",
                                (cur.lastrowid, binding(project), identity(cfg, route)))
            if counts[-1] is not None:
                con.execute("update dispatch set tokens=coalesce(tokens,0)+?, calls=calls+1 where job=?",
                            (counts[-1], rid))
        if observation is not None:
            from . import execution
            execution.append(con, rid, "result", observation, time.time())


def get_run(rid: str) -> dict | None:
    with db() as con:
        r = con.execute("select * from runs where id = ?", (rid,)).fetchone()
        if not r:
            return None
        out = dict(r)
        out["rule"] = rule(con, rid)
        out["checks"] = [dict(c) for c in con.execute(
            "select worker, revision, passed, detail from checks where run_id = ? order by id", (rid,))]
        out["attempts"] = [dict(a) for a in con.execute(
            "select worker, role, ok, rate_limited, verdict, substr(output, -2000) as output"
            " from attempts where run_id = ? order by id", (rid,))]
        return out


def rule(con, rid):
    row = con.execute("select * from milestone_rules where job=?", (rid,)).fetchone()
    if row:
        return dict(row) | {"files": json.loads(row["files"]),
                            "changed": json.loads(row["changed"]) if row["changed"] else None}


def continuations(con, limit=None):
    sql = """select c.*, f.files from continuations c left join followup_files f
             on c.objective=f.objective order by deadline desc"""
    if limit is not None:
        sql += " limit " + str(int(limit))
    return [dict(r) | {"files": json.loads(r["files"]) if r["files"] else []} for r in con.execute(sql)]


def list_runs(limit: int = 20, project: str | None = None) -> list[dict]:
    q = "select id, project, status, pattern, winner, branch, substr(task,1,60) as task from runs"
    args: tuple = ()
    if project:
        q += " where project = ?"
        args = (project,)
    q += " order by created desc limit ?"
    with db() as con:
        return [dict(r) for r in con.execute(q, (*args, limit))]


def cool_down(worker: str, seconds: float, reason: str) -> None:
    with db() as con:
        con.execute("insert or replace into cooldowns values (?,?,?)", (worker, time.time() + seconds, reason))


def cooling(worker: str) -> bool:
    with db() as con:
        r = con.execute("select until from cooldowns where worker = ?", (worker,)).fetchone()
        return bool(r and r["until"] > time.time())


def cooldowns() -> list[dict]:
    with db() as con:
        return [dict(r) for r in con.execute("select * from cooldowns where until > ?", (time.time(),))]


def dumps(obj) -> str:
    return json.dumps(obj, indent=2, default=str)


def kv_get(k: str) -> str | None:
    with db() as con:
        r = con.execute("select v from kv where k = ?", (k,)).fetchone()
        return r["v"] if r else None


def kv_set(k: str, v: str) -> None:
    with db() as con:
        con.execute("insert or replace into kv values (?,?)", (k, v))


def inbox() -> list[dict]:
    with db() as con:
        return [dict(r) for r in con.execute(
            "select id, project, status, pattern, winner, branch, substr(task,1,80) as task, summary"
            " from runs where status in ('ready','blocked') and not exists "
            "(select 1 from jobs where jobs.id=runs.id and state!='done') order by created desc")]
