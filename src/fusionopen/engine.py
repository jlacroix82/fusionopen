"""Execute a Plan with one of four patterns, inside per-attempt git worktrees.

single   first worker does it; later workers only take over if it can't run
cascade  workers in order (cheap first); each attempt judged; escalate on rejection
critique first cli worker implements, the others review the diff in parallel,
         the implementer revises once with the aggregated feedback
fanout   up to N cli workers attempt the task in parallel; the best passing diff wins

Every finished branch then goes through policy.py: hard floors, auto-merge rules, inbox.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import audit, execution, ledger, policy, project_guide, worktree
from .adapters import Result, run_worker
from .config import Config, Project
from .orchestrator import Plan

COOLDOWN_SECONDS = 60 * 60
FANOUT_MAX = 3
AUTO_MERGE_TRIES = 3

PREAMBLE = """You are one worker in FusionOpen, working in a git worktree of the project "{project}".
Follow AGENTS.md / CLAUDE.md in the repository if present. Make the change, run what checks you can,
and stop. Do not push, do not open pull requests, do not touch files outside this folder.
{feedback}
Task:
{task}"""

REVIEW_PROMPT = """Review this diff for the task below. List concrete problems (bugs, missed requirements,
risky or unrelated changes) as short bullets, most important first. If it is good, say "LGTM" and nothing else.
Do not edit any files.

Task:
{task}

Diff:
{diff}"""


@dataclass
class Outcome:
    run_id: str
    status: str  # answered | ready | blocked | merged | failed
    winner: str | None
    branch: str | None
    summary: str


# ---------- helpers ----------

def _judge_tests(project: Project, workdir: Path, *, frame=None, quality_env=None) -> tuple[bool | None, str]:
    """(passed, detail). passed is None when the project has no test command."""
    if not project.test:
        return None, "no test command configured"
    env = dict(os.environ, FUSIONOPEN_FRAME=str(frame)) if frame else None
    if quality_env:
        env = dict(env or os.environ, **quality_env)
    proc = subprocess.run(project.test, shell=True, cwd=workdir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600, env=env)
    tail = (proc.stdout + proc.stderr)[-3000:]
    return proc.returncode == 0, f"`{project.test}` exited {proc.returncode}\n{tail}"


def _measure(rid, project, path, result=None, phase="candidate"):
    started = time.monotonic()
    call = result.trace_id if result else None
    try:
        passed, detail = _judge_tests(project, path)
    except Exception as exc:
        failure = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "check_error"
        execution.event(rid, "error", phase=phase, call=call, failure=failure)
        raise
    execution.check(rid, phase, passed, call=call, started=started)
    return passed, detail


def _judge_model(cfg: Config, task: str, diff_text: str, rid=None) -> tuple[bool | None, str]:
    """None means a configured judge could not give a verdict. Keep the draft for review."""
    name = cfg.judge.get("worker")
    if not name:
        return True, "no judge model"
    worker = cfg.workers.get(name)
    if not worker or not worker.enabled or worker.type != "api":
        return None, f"judge {name} is not an enabled API worker"
    from .adapters.api_model import complete
    prompt = (f"Task:\n{task}\n\nDiff:\n{diff_text[:60000]}\n\n"
              "Does this diff correctly and completely do the task without unrelated changes? "
              "Answer ACCEPT or REJECT on the first line, then one short paragraph why.")
    res = execution.observe(rid, worker, "judge", prompt, lambda p: complete(cfg, worker, p))
    if not res.ok:
        return None, f"judge {name} unavailable"
    verdict = res.output.strip().partition("\n")[0].strip().upper()
    if verdict not in ("ACCEPT", "REJECT"):
        return None, f"judge {name} returned no valid verdict"
    return verdict == "ACCEPT", res.output.strip()


def _run(cfg: Config, rid: str, name: str, prompt: str, workdir: Path | None, role: str,
         readonly: bool = False, *, image=None) -> Result:
    call = execution.start_call(rid, cfg.workers[name], role, prompt, readonly, image)
    t0, started = time.time(), time.monotonic()
    try:
        if image is not None:
            from .adapters.api_model import complete
            res = complete(cfg, cfg.workers[name], prompt, image=image)
        else:
            res = run_worker(cfg, cfg.workers[name], prompt, workdir, readonly=readonly)
    except Exception as exc:
        execution.failed_call(rid, call, exc, started)
        raise
    res.trace_id = call
    observation = execution.result(call, res, started)
    if res.rate_limited:
        ledger.cool_down(name, COOLDOWN_SECONDS, res.output[-300:])
        audit.log("cooldown", run_id=rid, worker=name)
    usage = res.meta.get("usage")
    ledger.add_attempt(rid, name, role, res.ok, res.rate_limited, None if res.ok else "error", res.output, t0,
                       route=cfg.workers[name], usage=usage, cfg=cfg, observation=observation)
    extra = {}
    if res.meta.get("transport") == "acp":
        calls = res.meta.get("tool_calls") or []
        denied = [p for p in res.meta.get("permissions") or [] if not p.get("allowed")]
        extra = {"transport": "acp", "stop_reason": res.meta.get("stop_reason"),
                 "tool_calls": [{k: c.get(k) for k in ("kind", "title", "status")} for c in calls][:200],
                 "denied": denied[:50], "refused_writes": res.meta.get("refused_writes", [])[:50]}
    audit.log("attempt", run_id=rid, worker=name, role=role, ok=res.ok, rate_limited=res.rate_limited, **extra)
    return res


def _run_edit(cfg: Config, rid: str, name: str, prompt: str, workdir: Path, branch: str,
              role: str, message: str) -> tuple[Result, bool]:
    """Measure edits against the tree before the worker started, even if it commits."""
    before = worktree.head_tree(workdir) if branch else None
    res = _run(cfg, rid, name, prompt, workdir, role)
    if not res.ok or not branch:
        return res, res.ok  # In-place projects have no Git baseline.
    changed = worktree.commit_all(workdir, f"FusionOpen {rid}: {message}", before=before)
    execution.event(rid, "edit", call=res.trace_id, changed=changed)
    return res, changed


def _fail(rid: str, msg: str) -> Outcome:
    ledger.update_run(rid, status="failed", summary=msg, finished=time.time())
    audit.log("run_failed", run_id=rid, why=msg[:500])
    return Outcome(rid, "failed", None, None, msg)


def _finish(cfg: Config, project: Project, rid: str, task: str, name: str, workdir: Path, branch: str,
            summary: str, tests_passed: bool | None, *, review_error: str | None = None) -> Outcome:
    """Branch is done: apply hard floors, maybe auto-merge, otherwise leave it in the inbox."""
    worktree.remove(project, workdir, branch, delete_branch=False)
    if not branch:  # isolation: none, changes are already in place
        if review_error:
            return _fail(rid, f"{review_error}. Inspect the in-place edits in {project.path}.")
        ledger.update_run(rid, status="merged", winner=name, summary=summary, finished=time.time())
        return Outcome(rid, "merged", name, None, summary)
    problems = policy.check_floors(cfg, project, branch)
    execution.event(rid, "gate", policy_ok=not problems, review_ok=not review_error, selected=name)
    if review_error:
        problems.insert(0, review_error)
    if problems:
        msg = "BLOCKED by hard floors: " + "; ".join(problems)
        ledger.update_run(rid, status="blocked", winner=name, branch=branch, workdir=str(workdir),
                          summary=f"{msg}\n\n{summary}", finished=time.time())
        audit.log("blocked", run_id=rid, problems=problems)
        return Outcome(rid, "blocked", name, branch, f"{msg}\n\n{summary}")
    if tests_passed is True:
        with ledger.db(write=True) as con:
            con.execute("update dispatch set verified=1 where job=?", (rid,))
    merge_now, why = policy.auto_merge_decision(cfg, project, branch, task, tests_passed, rid=rid)
    if merge_now:
        merge_now, blocker = _auto_merge(project, rid, branch)
        why = blocker or why
        if not merge_now:
            execution.event(rid, "error", phase="merge", failure="merge_held")
            summary = f"not auto-merged: {why}\n\n{summary}"
    if merge_now:
        ledger.update_run(rid, status="merged", winner=name, branch=branch, workdir=str(workdir),
                          summary=f"auto-merged ({why})\n\n{summary}", finished=time.time())
        audit.log("auto_merged", run_id=rid, branch=branch, why=why)
        return Outcome(rid, "merged", name, branch, f"auto-merged ({why})\n\n{summary}")
    ledger.update_run(rid, status="ready", winner=name, branch=branch, workdir=str(workdir),
                      summary=summary, finished=time.time())
    audit.log("ready", run_id=rid, branch=branch, why=why)
    return Outcome(rid, "ready", name, branch, summary)


def _auto_merge(project: Project, rid: str, branch: str) -> tuple[bool, str]:
    """Merge only a result that passed the tests. Return (merged, why not).

    The branch was tested on the commit it started from. If the project has moved since,
    build the combined code in a scratch worktree and test that before touching the checkout.
    """
    try:
        for attempt in range(AUTO_MERGE_TRIES):
            head = worktree.revision(project)
            if project.test and worktree._git(project.path, "merge-base", head, branch) != head:
                path, scratch = worktree.create(project, rid, f"combined-{attempt}", base=head)
                try:
                    worktree.merge_into(path, branch)
                    passed, detail = _measure(rid, project, path, phase="combined")
                finally:
                    worktree.remove(project, path, scratch, delete_branch=True)
                audit.log("combined_tests", run_id=rid, base=head, passed=passed)
                if not passed:
                    return False, f"the project changed during the run and the combined code fails its tests\n{detail}"
            try:
                worktree.merge(project, branch, expect=head)
                return True, ""
            except worktree.HeadMoved:
                continue
        return False, "the project kept changing while the combined code was tested"
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def _cli_only(cfg: Config, names: list[str]) -> list[str]:
    return [n for n in names if cfg.workers[n].type == "cli"]


# ---------- patterns ----------

def _readonly(cfg: Config, plan: Plan, project: Project | None, task: str, rid: str) -> Outcome:
    errors = []
    for name in plan.workers:
        res = _run(cfg, rid, name, task, project.path if project else None, "answer", readonly=True)
        if res.ok:
            ledger.update_run(rid, status="answered", winner=name, summary=res.output[-4000:], finished=time.time())
            return Outcome(rid, "answered", name, None, res.output)
        errors.append(f"{name}: {res.output[:300]}")
    return _fail(rid, "every worker failed:\n" + "\n".join(errors))


def _sequential(cfg: Config, plan: Plan, project: Project, task: str, rid: str) -> Outcome:
    feedback, notes = "", []
    for i, name in enumerate(plan.workers):
        workdir, branch = worktree.create(project, rid, f"{i}-{name}")
        prompt = PREAMBLE.format(project=project.name, task=task, feedback=feedback)
        res, changed = _run_edit(cfg, rid, name, prompt, workdir, branch, "draft", task[:60])
        if not res.ok:
            notes.append(f"{name}: failed to run ({res.output[:200]})")
            worktree.remove(project, workdir, branch, delete_branch=True)
            continue  # both patterns fall through to the next worker when one can't run
        if not changed:
            notes.append(f"{name}: made no changes")
            feedback = f"A previous worker ({name}) made no changes. Its note:\n{res.output[-1500:]}\n"
            worktree.remove(project, workdir, branch, delete_branch=True)
            if plan.pattern == "single":
                break
            continue
        passed, why = _measure(rid, project, workdir, res)
        ok = passed is not False
        if ok and plan.pattern == "cascade" and branch:
            ok, why2 = _judge_model(cfg, task, worktree.diff(project, branch), rid)
            if cfg.judge.get("worker"):
                execution.event(rid, "review", call=res.trace_id, accepted=ok)
            if ok is None:
                return _finish(cfg, project, rid, task, name, workdir, branch,
                               res.output[-2000:], passed, review_error=why2)
            why = f"{why}\n{why2}"
        audit.log("verdict", run_id=rid, worker=name, accepted=ok)
        if ok:
            return _finish(cfg, project, rid, task, name, workdir, branch, res.output[-3000:], passed)
        notes.append(f"{name}: rejected ({why[:200]})")
        feedback = (f"A previous attempt by {name} was rejected. Judge said:\n{why[-2000:]}\n"
                    "Start fresh and avoid that problem.\n")
        worktree.remove(project, workdir, branch, delete_branch=True)
        if plan.pattern == "single":
            break
    return _fail(rid, "no attempt passed:\n" + "\n".join(notes))


def _review(cfg: Config, rid: str, name: str, task: str, diff_text: str, workdir: Path) -> Result:
    prompt = REVIEW_PROMPT.format(task=task, diff=diff_text[:60000])
    return _run(cfg, rid, name, prompt, workdir, "critique", readonly=True)


def _critique(cfg: Config, plan: Plan, project: Project, task: str, rid: str) -> Outcome:
    implementers = _cli_only(cfg, plan.workers)
    if not implementers:
        return _fail(rid, "critique needs at least one cli worker to implement")
    lead = implementers[0]
    reviewers = [n for n in plan.workers if n != lead]
    if not reviewers:
        return _fail(rid, "critique needs a reviewer distinct from the implementer")
    workdir, branch = worktree.create(project, rid, f"0-{lead}")
    prompt = PREAMBLE.format(project=project.name, task=task, feedback="")
    res, changed = _run_edit(cfg, rid, lead, prompt, workdir, branch, "draft", "draft")
    if not changed:
        worktree.remove(project, workdir, branch, delete_branch=True)
        return _fail(rid, f"{lead} produced no draft: {res.output[:300]}")
    diff_text = worktree.diff(project, branch) if branch else ""
    with ThreadPoolExecutor(max_workers=max(1, len(reviewers))) as pool:
        reviews = list(pool.map(lambda n: _review(cfg, rid, n, task, diff_text, workdir), reviewers))
    summary = res.output[-2000:]
    incomplete = [r.worker for r in reviews if not r.ok or not r.output.strip()]
    if incomplete:
        return _finish(cfg, project, rid, task, lead, workdir, branch, summary, None,
                       review_error=f"review failed or empty from {', '.join(incomplete)}. Tests skipped")
    issues = [(r.worker, r.output.strip()) for r in reviews if r.output.strip().upper() != "LGTM"]
    if issues:
        feedback = "Reviewers looked at your draft (already committed in this folder). Address what is valid:\n\n" + \
                   "\n\n".join(f"## {n}\n{r[:4000]}" for n, r in issues) + "\n"
        prompt = PREAMBLE.format(project=project.name, task=task, feedback=feedback)
        rev, changed = _run_edit(cfg, rid, lead, prompt, workdir, branch, "revise", "revise after critique")
        if not changed:
            reason = "revision failed" if not rev.ok else "revision made no changes"
            return _finish(cfg, project, rid, task, lead, workdir, branch, summary, None,
                           review_error=f"{lead} {reason} after critique. Tests skipped")
        summary = rev.output[-2000:] + f"\n\nRevised after feedback from {', '.join(n for n, _ in issues)}."
    else:
        summary += "\n\nAll reviewers: LGTM."
    passed, why = _measure(rid, project, workdir, rev if issues else res)
    if passed is False:
        worktree.remove(project, workdir, branch, delete_branch=True)
        return _fail(rid, f"tests failed after critique:\n{why}")
    return _finish(cfg, project, rid, task, lead, workdir, branch, summary, passed)


def _fanout(cfg: Config, plan: Plan, project: Project, task: str, rid: str) -> Outcome:
    if project.isolation == "none":
        return _fail(rid, "fanout needs a git repository (parallel attempts need separate worktrees)")
    names = _cli_only(cfg, plan.workers)[:int(cfg.raw.get("fanout_max", FANOUT_MAX))]
    if not names:
        return _fail(rid, "fanout needs cli workers")
    slots = [(n, *worktree.create(project, rid, f"{i}-{n}")) for i, n in enumerate(names)]
    prompt = PREAMBLE.format(project=project.name, task=task, feedback="")

    def attempt(slot):
        name, workdir, branch = slot
        res, changed = _run_edit(cfg, rid, name, prompt, workdir, branch, "fanout", name)
        if not changed:
            return None
        passed, _ = _measure(rid, project, workdir, res)
        if passed is False:
            return None
        # Only a real change can reach this point. None means no tests were configured.
        return slot, res, passed

    with ThreadPoolExecutor(max_workers=len(slots)) as pool:
        passing = [result for result in pool.map(attempt, slots) if result is not None]
    winner = _pick(cfg, project, task, passing, rid) if passing else None
    for slot in slots:
        if winner is None or slot is not winner[0]:
            worktree.remove(project, slot[1], slot[2], delete_branch=True)
    if winner is None:
        return _fail(rid, "no fanout attempt produced a passing change")
    (name, workdir, branch), res, passed = winner
    audit.log("fanout_winner", run_id=rid, worker=name, candidates=[s[0] for s, _, _ in passing])
    summary = res.output[-2500:] + f"\n\nPicked {name} out of {len(passing)} eligible attempt(s) from {', '.join(names)}."
    return _finish(cfg, project, rid, task, name, workdir, branch, summary, passed)


def _pick(cfg: Config, project: Project, task: str, passing, rid=None):
    if len(passing) == 1:
        return passing[0]
    name = cfg.judge.get("worker")
    if name and name in cfg.workers:
        from .adapters.api_model import complete
        blocks = "\n\n".join(f"### Candidate {i + 1} ({s[0]})\n{worktree.diff(project, s[2])[:20000]}"
                             for i, (s, _, _) in enumerate(passing))
        prompt = f"Task:\n{task}\n\n{blocks}\n\nWhich candidate is best? Reply with only its number."
        res = execution.observe(rid, cfg.workers[name], "selector", prompt,
                                lambda p: complete(cfg, cfg.workers[name], p))
        if res.ok:
            digits = "".join(c for c in res.output if c.isdigit())
            if digits and 1 <= int(digits[:2]) <= len(passing):
                return passing[int(digits[:2]) - 1]
    # Otherwise the smallest passing diff wins.
    return min(passing, key=lambda x: policy.stats(project, x[0][2]).changed_lines)


# ---------- entry points ----------

def execute(cfg: Config, plan: Plan, project: Project | None, task: str, *, rid: str | None = None) -> Outcome:
    rid = rid or ledger.new_run(project.name if project else "-", task, plan.effort, plan.pattern, plan.orchestrator)
    audit.log("run_started", run_id=rid, project=project.name if project else None, task=task[:500],
              pattern=plan.pattern, workers=plan.workers, orchestrator=plan.orchestrator)
    try:
        execution.begin(rid, project, plan)
        task = project_guide.brief(project, task)
        if plan.kind in ("ask", "review") or project is None:
            return _readonly(cfg, plan, project, task, rid)
        if project.isolation == "none" and project_guide.protections(project):
            return _fail(rid, "approved project protections require worktree isolation for edits")
        if plan.pattern == "critique":
            return _critique(cfg, plan, project, task, rid)
        if plan.pattern == "fanout":
            return _fanout(cfg, plan, project, task, rid)
        return _sequential(cfg, plan, project, task, rid)
    except Exception as e:  # keep the ledger honest on crashes
        _fail(rid, f"{type(e).__name__}: {e}")
        audit.log("run_crashed", run_id=rid, traceback=traceback.format_exc()[-4000:])
        raise


def accept(cfg: Config, rid: str, force: bool = False) -> str:
    from . import objectives
    run = ledger.get_run(rid)
    if not run or run["status"] not in ("ready", "blocked") or not run["branch"]:
        raise RuntimeError(f"run {rid} has no branch waiting for review")
    if run["status"] == "blocked" and not force:
        raise RuntimeError(f"run {rid} is blocked by a hard floor; review it with `fo diff {rid}` "
                           f"and use `fo accept {rid} --force` if you are sure")
    decision = objectives.decide(cfg, run, merge=True)
    if decision is not None:
        return decision
    project = cfg.projects[run["project"]]
    if not force and project_guide.protections(project) and policy.check_floors(cfg, project, run["branch"]):
        raise RuntimeError("project protections now block this branch, review the diff before forcing acceptance")
    out = worktree.merge(project, run["branch"])
    ledger.update_run(rid, status="merged")
    audit.log("merged", run_id=rid, branch=run["branch"], forced=force)
    return out


def discard(cfg: Config, rid: str) -> None:
    from . import objectives
    run = ledger.get_run(rid)
    if not run:
        raise RuntimeError(f"no run {rid}")
    if run["pattern"] == "studio":
        raise RuntimeError("studio revisions are retained for the board")
    if objectives.decide(cfg, run, merge=False) is not None:
        return
    if run["branch"]:
        project = cfg.projects[run["project"]]
        worktree.remove(project, Path(run["workdir"] or "/nonexistent"), run["branch"], delete_branch=True)
    ledger.update_run(rid, status="discarded")
    audit.log("discarded", run_id=rid)


def shell_quote(cmd: list[str]) -> str:
    return " ".join(shlex.quote(c) for c in cmd)
