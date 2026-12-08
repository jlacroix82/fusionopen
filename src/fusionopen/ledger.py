"""SQLite ledger: every run and attempt, plus cooldowns for exhausted workers."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager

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
"""


@contextmanager
def db():
    home().mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(home() / "ledger.sqlite", timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    try:
        yield con
        con.commit()
    finally:
        con.close()


def new_run(project: str, task: str, effort: str, pattern: str, orchestrator: str) -> str:
    rid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    with db() as con:
        con.execute("insert into runs (id, project, task, effort, pattern, orchestrator, status, created)"
                    " values (?,?,?,?,?,?,?,?)",
                    (rid, project, task, effort, pattern, orchestrator, "running", time.time()))
    return rid


def update_run(rid: str, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    with db() as con:
        con.execute(f"update runs set {cols} where id = ?", (*fields.values(), rid))


def add_attempt(rid: str, worker: str, role: str, ok: bool, rate_limited: bool,
                verdict: str | None, output: str, started: float) -> None:
    with db() as con:
        con.execute("insert into attempts (run_id, worker, role, ok, rate_limited, verdict, output, started, finished)"
                    " values (?,?,?,?,?,?,?,?,?)",
                    (rid, worker, role, int(ok), int(rate_limited), verdict, output[-20000:], started, time.time()))


def get_run(rid: str) -> dict | None:
    with db() as con:
        r = con.execute("select * from runs where id = ?", (rid,)).fetchone()
        if not r:
            return None
        out = dict(r)
        out["attempts"] = [dict(a) for a in con.execute(
            "select worker, role, ok, rate_limited, verdict, substr(output, -2000) as output"
            " from attempts where run_id = ? order by id", (rid,))]
        return out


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
            " from runs where status in ('ready','blocked') order by created desc")]
