"""Pluggable orchestrators. Each turns a task into a Plan: which pattern, which workers.

kind "rules": config rules only. kind "model": a planner model (any api worker)
chooses, constrained to the workers you enabled; falls back to rules on any error.
An agent CLI or Hermes can also lead, by calling FusionOpen's MCP tools with an
explicit pattern and workers (see mcp_server.py); that path skips planning.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from . import hardware, ledger
from .config import Config, Project

PATTERNS = ("single", "cascade", "critique", "fanout")
KINDS = ("ask", "review", "code")

_ASK = re.compile(r"^\s*(what|why|how|where|when|which|who|explain|summari[sz]e|describe|is |are |does |do |can |should )", re.I)
_REVIEW = re.compile(r"\b(review|audit|critique|look over|check (my|the) (diff|changes|pr))\b", re.I)
_EDIT_REQUEST = re.compile(
    r"^\s*(?:can|could|would|will)\s+you\s+(?:please\s+)?"
    r"(?:implement|fix|refactor|add|update|modify|rename|replace)\b", re.I,
)


def classify(task: str) -> str:
    if _REVIEW.search(task):
        return "review"
    # Only match a direct request. "Can you explain how to fix this?" stays read-only.
    if _EDIT_REQUEST.match(task):
        return "code"
    if _ASK.search(task) or task.rstrip().endswith("?"):
        return "ask"
    return "code"


@dataclass
class Plan:
    kind: str
    pattern: str
    workers: list[str]
    effort: str
    orchestrator: str
    reason: str = ""
    skipped: dict[str, str] = field(default_factory=dict)


def _available(cfg: Config, project: Project | None, names: list[str], kind: str,
               skipped: dict[str, str], lenient: bool = False) -> list[str]:
    """Usable workers in order. lenient keeps api workers for code tasks (critique reviewers)."""
    enabled = cfg.enabled_workers(project)
    out = []
    for n in names:
        w = cfg.workers.get(n)
        if not w:
            skipped[n] = "not defined"
        elif n not in enabled:
            skipped[n] = "disabled or not allowed for this project"
        elif ledger.cooling(n):
            skipped[n] = "cooling down after a usage limit"
        elif issue := hardware.local_issue(w):
            skipped[n] = issue
        elif kind == "code" and w.type != "cli" and not lenient:
            skipped[n] = "api workers can't edit files; use an opencode worker for that model"
        else:
            out.append(n)
    return out


def _finalize(cfg: Config, kind: str, pattern: str, workers: list[str], skipped: dict[str, str]) -> list[str]:
    """Api workers can't edit files: for code they only stay as critique reviewers, never first."""
    if kind != "code":
        return workers
    if pattern == "critique":
        cli = [w for w in workers if cfg.workers[w].type == "cli"]
        return cli[:1] + [w for w in workers if w not in cli[:1]] if cli else []
    out = []
    for w in workers:
        if cfg.workers[w].type == "cli":
            out.append(w)
        else:
            skipped[w] = "api workers can't edit files; use an opencode worker for that model"
    return out


def _rule_match(rule: dict, kind: str, effort: str) -> bool:
    when = rule.get("when") or {}
    for key, val in (("kind", kind), ("effort", effort)):
        want = when.get(key)
        if want is None:
            continue
        if isinstance(want, list) and val not in want:
            return False
        if isinstance(want, str) and val != want:
            return False
    return True


def plan_rules(cfg: Config, task: str, project: Project | None, effort: str,
               kind: str | None = None, label: str = "rules") -> Plan:
    kind = kind or classify(task)
    skipped: dict[str, str] = {}
    for rule in cfg.rules:
        if not _rule_match(rule, kind, effort):
            continue
        workers = _available(cfg, project, rule.get("workers") or [], kind, skipped, lenient=True)
        pattern = rule.get("pattern", "single")
        if effort == "max" and kind == "code":
            # Max: strong implementer first, everyone else reviews (critique).
            strong = [w for w in workers if cfg.workers[w].tier == "strong"]
            rest = [w for w in workers if w not in strong]
            workers = strong + rest
            pattern = "critique" if len(workers) > 1 else "cascade"
        workers = _finalize(cfg, kind, pattern, workers, skipped)
        if not workers:
            continue
        return Plan(kind, pattern, workers, effort, label, f"matched rule {rule.get('when')}", skipped)
    # No rule matched: every enabled worker that fits, cheap first.
    names = sorted((n for n, w in cfg.enabled_workers(project).items() if not w.pool),
                   key=lambda n: cfg.workers[n].tier != "cheap")
    pattern = "single" if effort == "standard" or kind != "code" else "cascade"
    workers = _finalize(cfg, kind, pattern, _available(cfg, project, names, kind, skipped, lenient=True), skipped)
    if not workers:
        raise RuntimeError(f"no usable worker for a {kind} task. Skipped: {skipped or 'none enabled'}")
    return Plan(kind, pattern, workers, effort, label, "no rule matched; using all enabled workers", skipped)


PLANNER_SYSTEM = """You route software tasks to AI workers. Reply with JSON only:
{"kind": "ask|review|code", "pattern": "single|cascade", "workers": ["name", ...], "reason": "short"}
- single: the first worker does it; later ones are fallbacks.
- cascade: try workers in order, cheapest first; each attempt is tested and the next escalates if it fails.
- critique: the first cli worker implements, all others review the diff, the implementer revises. For hard, high-stakes changes.
- fanout: several cli workers try in parallel, the best passing diff wins. For hard bugs when quota allows.
- Only "cli" workers can edit files (needed for code). Prefer cheap tiers for small tasks.
- Save strong-tier subscription workers for hard tasks; higher effort justifies more of them."""


def plan_model(cfg: Config, task: str, project: Project | None, effort: str) -> Plan:
    from .adapters.api_model import complete

    name = cfg.orchestrator.get("model")
    if not name or name not in cfg.workers or cfg.workers[name].type != "api" or cfg.workers[name].pool:
        return plan_rules(cfg, task, project, effort, label="rules (no planner model configured)")
    roster = [{"name": n, "type": w.type, "tier": w.tier, "model": w.model or w.preset}
              for n, w in cfg.enabled_workers(project).items()
              if not w.pool and not ledger.cooling(n) and not hardware.local_issue(w)]
    prompt = json.dumps({"task": task, "effort": effort, "workers": roster,
                         "project": project.name if project else None})
    res = complete(cfg, cfg.workers[name], prompt, system=PLANNER_SYSTEM)
    try:
        m = re.search(r"\{.*\}", res.output, re.S)
        data = json.loads(m.group(0)) if (res.ok and m) else None
        kind = data["kind"] if data and data.get("kind") in KINDS else classify(task)
        pattern = data["pattern"] if data and data.get("pattern") in PATTERNS else None
        skipped: dict[str, str] = {}
        workers = _available(cfg, project, list(data.get("workers") or []), kind, skipped, lenient=True) if data else []
        workers = [n for n in workers if not cfg.workers[n].pool]
        workers = _finalize(cfg, kind, pattern, workers, skipped) if pattern else []
        if not (pattern and workers):
            raise ValueError("planner returned no usable plan")
        return Plan(kind, pattern, workers, effort, f"model:{name}", data.get("reason", ""), skipped)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        p = plan_rules(cfg, task, project, effort, label=f"rules (planner fell back: {e})")
        return p


def make_plan(cfg: Config, task: str, project: Project | None, effort: str | None = None,
              pattern: str | None = None, workers: list[str] | None = None,
              orchestrator: str | None = None) -> Plan:
    effort = effort or (project.effort if project and project.effort else None) or cfg.default_effort
    if workers:  # explicit choice from the user or a lead agent
        kind = classify(task)
        skipped: dict[str, str] = {}
        pat = pattern or "single"
        avail = _finalize(cfg, kind, pat, _available(cfg, project, workers, kind, skipped, lenient=True), skipped)
        if not avail:
            raise RuntimeError(f"none of the requested workers can run this task: {skipped}")
        return Plan(kind, pat, avail, effort, "explicit", "workers chosen by caller", skipped)
    kind_of = orchestrator or cfg.orchestrator.get("kind", "rules")
    plan = plan_model(cfg, task, project, effort) if kind_of == "model" else plan_rules(cfg, task, project, effort)
    if pattern and pattern != plan.pattern:
        plan.pattern = pattern
        plan.workers = _finalize(cfg, plan.kind, pattern, plan.workers, plan.skipped)
        if not plan.workers:
            raise RuntimeError(f"no usable worker for pattern {pattern}: {plan.skipped}")
    return plan
