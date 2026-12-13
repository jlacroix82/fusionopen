"""MCP server so Hermes (or Claude Code, Codex, Antigravity) can use FusionOpen as a tool.

When a lead agent calls run_task with explicit workers, it is the orchestrator;
without them, FusionOpen's configured orchestrator plans. Merging stays a human step:
there is deliberately no accept tool.
"""

from __future__ import annotations

from . import config, coordinator, ledger, objectives, worktree
from .orchestrator import make_plan

try:  # mcp >= 2
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore

server = _Server("fusionopen", instructions=(
    "FusionOpen routes coding tasks across the user's agent CLIs, API models and local models. "
    "Use list_projects and list_workers first. Prefer submit_task with a stable request key and "
    "check task_status. For multi-step work, use draft_objective and wait for the owner to start it. "
    "Call objective_handoff before proposing a next milestone. Code changes land on a "
    "branch for the user to review and merge themselves."))


@server.tool()
def list_projects() -> list[dict]:
    """Projects the user registered, with their folders and test commands."""
    return [{"name": p.name, "path": str(p.path), "test": p.test, "workers": p.workers}
            for p in config.load().projects.values()]


@server.tool()
def list_workers() -> list[dict]:
    """Enabled workers: name, type (cli edits files, api answers only), tier, cooling state."""
    cfg = config.load()
    return [{"name": n, "type": w.type, "tier": w.tier, "model": w.model or w.preset,
             "cooling_down": ledger.cooling(n)} for n, w in cfg.enabled_workers().items()]


@server.tool()
def plan_task(task: str, project: str | None = None, effort: str | None = None) -> dict:
    """Show how FusionOpen's orchestrator would route a task, without running it."""
    cfg = config.load()
    p = make_plan(cfg, task, cfg.projects.get(project) if project else None, effort=effort)
    return p.__dict__


@server.tool()
def run_task(task: str, project: str | None = None, effort: str | None = None,
             pattern: str | None = None, workers: list[str] | None = None) -> dict:
    """Run a task. Pass workers (in order) to choose them yourself; omit to let FusionOpen plan.
    effort: standard | high | max. pattern: single | cascade | critique | fanout.
    Normally blocks until the run finishes. A busy or paused route can return a queued ID.
    Code lands on a branch; hard floors and the user's
    auto-merge rules decide whether it merges or waits in the inbox."""
    cfg = config.load()
    proj = cfg.projects.get(project) if project else None
    if project and not proj:
        raise ValueError(f"unknown project {project}")
    plan = make_plan(cfg, task, proj, effort=effort, pattern=pattern, workers=workers)
    if plan.kind == "code" and proj is None:
        raise ValueError("code tasks need a project")
    out = coordinator.run_now(cfg, plan, proj, task)
    return {"run_id": out.run_id, "status": out.status, "winner": out.winner,
            "branch": out.branch, "plan": plan.__dict__, "summary": out.summary[-4000:]}


@server.tool()
def submit_task(task: str, request_key: str, project: str | None = None,
                workers: list[str] | None = None, effort: str | None = None,
                pattern: str | None = None, priority: int = 0) -> dict:
    """Queue once and return the ID immediately. Requires fo coordinator or fo serve to dispatch."""
    rid = coordinator.request(config.load(), task, project, effort=effort, workers=workers,
                              pattern=pattern, key=request_key, priority=priority)
    return coordinator.get(rid)


@server.tool()
def task_status(job_id: str) -> dict:
    """Check a queued task. A silent assignment is held for reconciliation, never resubmit it."""
    return coordinator.get(job_id)


@server.tool()
def draft_objective(goal: str, project: str, criteria: str, steps: list[str], lead: str,
                    request_key: str, partner: str | None = None, reviewer: str | None = None,
                    planner: str | None = None, mode: str = "supervised", budget: int = 1,
                    priority: int = 0) -> dict:
    """Save proposed milestones for owner approval. Does not start work or call a model.
    Use a stable request_key. The lead and optional rescue partner must edit via CLI.
    Supervised stops at every step. Batch stops at the step budget for review.
    A planner would send the brief to an API after the last merge. Omit unless requested.
    """
    if not request_key.strip():
        raise ValueError("provide a stable request key")
    oid = objectives.create(goal=goal, project=project, criteria=criteria, steps=steps, lead=lead,
                            request_key=request_key, partner=partner, reviewer=reviewer, planner=planner,
                            mode=mode, budget=budget, priority=priority)
    return {"objective_id": oid, "state": next(o["state"] for o in objectives.listing() if o["id"] == oid)}


@server.tool()
def list_objectives() -> list[dict]:
    """Goals, milestones, approval status and progress."""
    return objectives.listing()


@server.tool()
def objective_handoff(objective_id: str) -> dict:
    """Read the objective brief, verified progress and next action."""
    return objectives.handoff(objective_id)


@server.tool()
def propose_milestone(objective_id: str, task: str) -> dict:
    """Suggest one concrete follow-up for a completed objective. A person must approve it."""
    objectives.propose(objective_id, task)
    return {"status": "awaiting approval"}


@server.tool()
def run_status(run_id: str) -> dict:
    """A run's status, attempts and verdicts."""
    return ledger.get_run(run_id) or {"error": f"no run {run_id}"}


@server.tool()
def run_diff(run_id: str) -> str:
    """The diff of a run that is ready for review."""
    cfg = config.load()
    r = ledger.get_run(run_id)
    if not r or not r["branch"]:
        return "that run has no branch"
    return worktree.diff(cfg.projects[r["project"]], r["branch"])[:100000]


@server.tool()
def inbox() -> list[dict]:
    """Runs waiting for the user's review (ready) or blocked by a hard floor."""
    return ledger.inbox()


@server.tool()
def recent_runs(limit: int = 10, project: str | None = None) -> list[dict]:
    """Recent runs across projects."""
    return ledger.list_runs(limit, project)


def serve(transport: str = "stdio") -> None:
    server.run(transport)
