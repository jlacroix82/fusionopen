"""Execute a Plan: Single or Cascade, with worktrees, judging and the ledger."""

from __future__ import annotations

import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from . import ledger, worktree
from .adapters import Result, run_worker
from .config import Config, Project
from .orchestrator import Plan

COOLDOWN_SECONDS = 60 * 60

PREAMBLE = """You are one worker in FusionOpen, working in a git worktree of the project "{project}".
Follow AGENTS.md / CLAUDE.md in the repository if present. Make the change, run what checks you can,
and stop. Do not push, do not open pull requests, do not touch files outside this folder.
{feedback}
Task:
{task}"""


@dataclass
class Outcome:
    run_id: str
    status: str  # ready | answered | failed | no_change
    winner: str | None
    branch: str | None
    summary: str


def _judge_tests(project: Project, workdir: Path) -> tuple[bool, str]:
    if not project.test:
        return True, "no test command configured"
    proc = subprocess.run(project.test, shell=True, cwd=workdir, capture_output=True, text=True, timeout=3600)
    tail = (proc.stdout + proc.stderr)[-3000:]
    return proc.returncode == 0, f"`{project.test}` exited {proc.returncode}\n{tail}"


def _judge_model(cfg: Config, task: str, diff_text: str) -> tuple[bool, str]:
    name = cfg.judge.get("worker")
    if not name or name not in cfg.workers:
        return True, "no judge model"
    from .adapters.api_model import complete
    prompt = (f"Task:\n{task}\n\nDiff:\n{diff_text[:60000]}\n\n"
              "Does this diff correctly and completely do the task without unrelated changes? "
              "Answer ACCEPT or REJECT on the first line, then one short paragraph why.")
    res = complete(cfg, cfg.workers[name], prompt)
    if not res.ok:
        return True, f"judge unavailable ({res.output[:200]}); accepted on tests alone"
    return res.output.strip().upper().startswith("ACCEPT"), res.output.strip()


def _note_limit(res: Result) -> None:
    if res.rate_limited:
        ledger.cool_down(res.worker, COOLDOWN_SECONDS, res.output[-300:])


def _readonly(cfg: Config, plan: Plan, project: Project | None, task: str, rid: str) -> Outcome:
    workdir = project.path if project else None
    errors = []
    for name in plan.workers:
        t0 = time.time()
        res = run_worker(cfg, cfg.workers[name], task, workdir, readonly=True)
        _note_limit(res)
        ledger.add_attempt(rid, name, "answer", res.ok, res.rate_limited, None, res.output, t0)
        if res.ok:
            ledger.update_run(rid, status="answered", winner=name, summary=res.output[-4000:], finished=time.time())
            return Outcome(rid, "answered", name, None, res.output)
        errors.append(f"{name}: {res.output[:300]}")
    msg = "every worker failed:\n" + "\n".join(errors)
    ledger.update_run(rid, status="failed", summary=msg, finished=time.time())
    return Outcome(rid, "failed", None, None, msg)


def _code(cfg: Config, plan: Plan, project: Project, task: str, rid: str) -> Outcome:
    feedback = ""
    notes = []
    # single: first worker, later ones only as fallbacks when a worker can't run (limit/error).
    # cascade: every worker gets a turn until one passes the judge.
    for i, name in enumerate(plan.workers):
        workdir, branch = worktree.create(project, rid, f"{i}-{name}")
        prompt = PREAMBLE.format(project=project.name, task=task, feedback=feedback)
        t0 = time.time()
        res = run_worker(cfg, cfg.workers[name], prompt, workdir)
        _note_limit(res)
        if not res.ok:
            ledger.add_attempt(rid, name, "draft", False, res.rate_limited, "error", res.output, t0)
            notes.append(f"{name}: failed to run ({res.output[:200]})")
            worktree.remove(project, workdir, branch, delete_branch=True)
            continue
        changed = worktree.commit_all(workdir, f"FusionOpen {rid}: {task[:60]}") if branch else True
        if not changed:
            ledger.add_attempt(rid, name, "draft", True, False, "no change", res.output, t0)
            notes.append(f"{name}: made no changes")
            feedback = f"A previous worker ({name}) made no changes. Its note:\n{res.output[-1500:]}\n"
            worktree.remove(project, workdir, branch, delete_branch=True)
            if plan.pattern == "single":
                break
            continue
        ok, why = _judge_tests(project, workdir)
        if ok and plan.pattern == "cascade":
            ok, why2 = _judge_model(cfg, task, worktree.diff(project, branch) if branch else "")
            why = f"{why}\n{why2}"
        verdict = "accepted" if ok else "rejected"
        ledger.add_attempt(rid, name, "draft", True, False, verdict, f"{res.output}\n---\n{why}", t0)
        if ok:
            worktree.remove(project, workdir, branch, delete_branch=False)  # keep branch for review
            summary = res.output[-3000:]
            ledger.update_run(rid, status="ready", winner=name, branch=branch, workdir=str(workdir),
                              summary=summary, finished=time.time())
            return Outcome(rid, "ready", name, branch, summary)
        notes.append(f"{name}: rejected by judge")
        feedback = (f"A previous attempt by {name} was rejected. Judge said:\n{why[-2000:]}\n"
                    "Start fresh and avoid that problem.\n")
        worktree.remove(project, workdir, branch, delete_branch=True)
        if plan.pattern == "single":
            break
    msg = "no attempt passed:\n" + "\n".join(notes)
    ledger.update_run(rid, status="failed", summary=msg, finished=time.time())
    return Outcome(rid, "failed", None, None, msg)


def execute(cfg: Config, plan: Plan, project: Project | None, task: str) -> Outcome:
    rid = ledger.new_run(project.name if project else "-", task, plan.effort, plan.pattern, plan.orchestrator)
    try:
        if plan.kind in ("ask", "review") or project is None:
            return _readonly(cfg, plan, project, task, rid)
        return _code(cfg, plan, project, task, rid)
    except Exception as e:  # keep the ledger honest on crashes
        ledger.update_run(rid, status="failed", summary=f"{type(e).__name__}: {e}", finished=time.time())
        raise


def accept(cfg: Config, rid: str) -> str:
    run = ledger.get_run(rid)
    if not run or run["status"] != "ready" or not run["branch"]:
        raise RuntimeError(f"run {rid} has no branch ready to accept")
    project = cfg.projects[run["project"]]
    out = worktree.merge(project, run["branch"])
    ledger.update_run(rid, status="merged")
    return out


def discard(cfg: Config, rid: str) -> None:
    run = ledger.get_run(rid)
    if not run:
        raise RuntimeError(f"no run {rid}")
    if run["branch"]:
        project = cfg.projects[run["project"]]
        worktree.remove(project, Path(run["workdir"] or "/nonexistent"), run["branch"], delete_branch=True)
    ledger.update_run(rid, status="discarded")


def shell_quote(cmd: list[str]) -> str:
    return " ".join(shlex.quote(c) for c in cmd)
