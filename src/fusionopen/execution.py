"""Record structured observations at the point of execution.

Never write prompts, replies, arguments, file names, diffs or test logs to the
trace. The existing private run ledger has its own, separate retention policy.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time

from . import ledger


def append(db, rid, kind, facts, at):
    cur = db.execute("""insert into trace_events(run_id,at,kind,facts)
                      select ?,?,?,? where exists(select 1 from trace_runs where run_id=?)""",
                     (rid, at, kind, json.dumps(facts, sort_keys=True, separators=(",", ":")), rid))
    return cur.lastrowid if cur.rowcount else None


def begin(rid, project, plan):
    if not project:
        return
    from .inference import binding
    with ledger.db(write=True) as db:
        row = db.execute("select * from runs where id=? and project=?", (rid, project.name)).fetchone()
        if not row:
            return
        key = [row["task"], row["pattern"], row["effort"], project.test, project.isolation]
        contract = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        if db.execute("insert or ignore into trace_runs values(?,?,?)",
                      (rid, binding(project), contract)).rowcount:
            append(db, rid, "start", {"workers": list(plan.workers), "pattern": row["pattern"],
                                     "effort": row["effort"], "isolated": project.isolation == "worktree",
                                     "test_configured": bool(project.test)},
                   row["created"])


def event(rid, kind, **facts):
    with ledger.db(write=True) as db:
        return append(db, rid, kind, facts, time.time())


def start_call(rid, worker, role, prompt, readonly, image):
    body = prompt.encode("utf-8", errors="replace")
    # Only detect exact duplicates within one execution. Never expose this key.
    signature = hashlib.sha256(rid.encode() + b"\0" + body).hexdigest() if image is None else None
    return event(rid, "call", worker=worker.name, role=role, model=worker.model,
                 provider=worker.provider or worker.preset, transport=worker.transport if worker.type == "cli" else "api",
                 readonly=readonly, image=image is not None, prompt_bytes=len(body), signature=signature)


def milliseconds(start):
    return max(0, round(1000 * (time.monotonic() - start)))


def failed_call(rid, call, exc, started):
    reason = "timeout" if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) else "exception"
    event(rid, "result", call=call, ok=False, failure=reason, ms=milliseconds(started))


def result(call, res, started):
    incoming, cached, outgoing, total = ledger.token_counts(res.meta.get("usage"))
    denied = sum(not p.get("allowed") for p in res.meta.get("permissions") or [] if isinstance(p, dict))
    failure = None
    if not res.ok:
        failure = ("rate_limit" if res.rate_limited else "permission" if denied else
                   "tool_exit" if res.exit_code else "worker_error")
    return dict(call=call, ok=bool(res.ok), failure=failure, ms=milliseconds(started),
                input_tokens=incoming, cached_tokens=cached, output_tokens=outgoing, total_tokens=total,
                output_bytes=len(res.output.encode("utf-8", errors="replace")),
                tools=len(res.meta.get("tool_calls") or []), denied=denied,
                refused=len(res.meta.get("refused_writes") or []))


def check(rid, phase, passed, *, call=None, started=None, revision=None):
    """Only coordinator-run checks may supply a machine-test label."""
    event(rid, "check", phase=phase, passed=passed, call=call, revision=revision,
          ms=milliseconds(started) if started is not None else None)


def observe(rid, worker, role, prompt, complete):
    """Observe an existing judge call without turning it into a billable worker attempt."""
    if not rid:
        return complete(prompt)
    call = start_call(rid, worker, role, prompt, True, None)
    started = time.monotonic()
    try:
        res = complete(prompt)
    except Exception as exc:
        failed_call(rid, call, exc, started)
        raise
    event(rid, "result", **result(call, res, started))
    return res
