"""MCP server so Hermes (or Claude Code, Codex, Antigravity) can use FusionOpen as a tool.

When a lead agent calls run_task with explicit workers, it is the orchestrator;
without them, FusionOpen's configured orchestrator plans. Merging stays a human step:
there is deliberately no accept tool.
"""

from __future__ import annotations

from . import config, engine, ledger, worktree
from .orchestrator import make_plan

try:  # mcp >= 2
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore

server = _Server("fusionopen", instructions=(
    "FusionOpen routes coding tasks across the user's agent CLIs, API models and local models. "
    "Use list_projects and list_workers first. run_task returns a run id; code changes land on a "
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
    Blocks until the run finishes. Code lands on a branch; hard floors and the user's
    auto-merge rules decide whether it merges or waits in the inbox."""
    cfg = config.load()
    proj = cfg.projects.get(project) if project else None
    if project and not proj:
        raise ValueError(f"unknown project {project}")
    plan = make_plan(cfg, task, proj, effort=effort, pattern=pattern, workers=workers)
    if plan.kind == "code" and proj is None:
        raise ValueError("code tasks need a project")
    out = engine.execute(cfg, plan, proj, task)
    return {"run_id": out.run_id, "status": out.status, "winner": out.winner,
            "branch": out.branch, "plan": plan.__dict__, "summary": out.summary[-4000:]}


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
