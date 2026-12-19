"""Configuration: ~/.fusionopen/config.yaml (workers, providers, orchestrator, rules)
and ~/.fusionopen/projects.yaml (the folders the user registered)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import presets


def home() -> Path:
    return Path(os.environ.get("FUSIONOPEN_HOME", Path.home() / ".fusionopen")).expanduser()


DEFAULT_CONFIG = """\
# FusionOpen configuration. See README.md for every option.

# Who decides where a task goes. kind: rules | model
#   rules: only the rules below, no model call (free, predictable)
#   model: a planner model (any worker of type "api") picks pattern and workers;
#          falls back to rules if the model call fails.
# To make Claude Code, Codex or Hermes the lead instead, connect them to
# `fo mcp` and let them call fusion tools (see README, "Agent as orchestrator").
orchestrator:
  kind: rules
  # model: local-coder

# Effort: standard = one worker; high = cascade (cheap first, escalate on failure);
# max = cascade that starts at the strong tier and adds a reviewer.
default_effort: standard

# Providers for API keys and local servers. Keys are read from env vars, never stored here.
providers:
  # Any OpenAI-compatible local server. Common defaults (pick yours):
  #   Ollama http://localhost:11434/v1   LM Studio http://localhost:1234/v1
  #   llama.cpp server http://localhost:8080/v1   vLLM http://localhost:8000/v1
  #   LocalAI http://localhost:8080/v1   Jan http://localhost:1337/v1
  #   text-generation-webui http://localhost:5000/v1   KoboldCpp http://localhost:5001/v1
  #   SGLang http://localhost:30000/v1
  # `fo doctor` probes local endpoints: models list, a tiny chat, and tool calling.
  local:
    base_url: http://localhost:11434/v1
  openrouter:
    base_url: https://openrouter.ai/api/v1
    api_key_env: OPENROUTER_API_KEY
  openai:
    base_url: https://api.openai.com/v1
    api_key_env: OPENAI_API_KEY
  anthropic:
    kind: anthropic
    base_url: https://api.anthropic.com/v1
    api_key_env: ANTHROPIC_API_KEY
  opencode-zen:
    base_url: https://opencode.ai/zen/v1
    api_key_env: OPENCODE_API_KEY

# Workers. type: cli (an official agent CLI that edits files in a worktree)
#              api  (a raw model: answers, plans, reviews, judging; never edits files)
# tier: cheap | strong. Cascade drafts with cheap and escalates to strong.
# Only enabled workers are used. Run `fo doctor` to see which CLIs are installed.
workers:
  claude:
    type: cli
    preset: claude          # official Claude Code CLI, your subscription sign-in
    profile: default        # sign in with: fo auth claude
    tier: strong
    enabled: true
  codex:
    type: cli
    preset: codex           # official Codex CLI, ChatGPT sign-in or OPENAI_API_KEY
    profile: default
    tier: strong
    enabled: true
  antigravity:
    type: cli
    preset: agy
    transport: acp          # talk to `agy acp` over the Agent Client Protocol (or: print)
    profile: default
    tier: strong
    enabled: false
  opencode-local:
    type: cli
    preset: opencode        # OpenCode drives any API/local model as a file-editing agent
    model: local/qwen3-coder
    tier: cheap
    enabled: false
  local-coder:
    type: api
    provider: local
    model: qwen3-coder
    tier: cheap
    enabled: false
  openrouter:
    type: api
    provider: openrouter
    model: anthropic/claude-sonnet-4.5
    tier: strong
    enabled: false

# Rules used by the rules orchestrator (and as the model orchestrator's fallback).
# First match wins. kind is guessed from the task text: ask | review | code.
rules:
  - when: {kind: ask}
    pattern: single
    workers: [local-coder, openrouter, claude]
  - when: {kind: review}
    pattern: single
    workers: [codex, claude]
  - when: {kind: code, effort: standard}
    pattern: single
    workers: [codex, claude]
  - when: {kind: code}
    pattern: cascade
    workers: [opencode-local, codex, claude]

# Judge for cascades: the project's test command always runs if set.
# Optionally an api worker also reviews the diff.
judge:
  worker: null
"""


@dataclass
class Worker:
    name: str
    type: str  # cli | api
    tier: str = "strong"
    enabled: bool = True
    preset: str | None = None
    profile: str = "default"
    provider: str | None = None
    model: str | None = None
    command: list[str] | None = None  # override preset command template
    readonly_command: list[str] | None = None
    login: list[str] | None = None
    env: dict[str, str] = field(default_factory=dict)
    timeout: int = 3600
    transport: str = "print"  # cli workers: print (headless -p mode) | acp (Agent Client Protocol)
    acp_command: list[str] | None = None  # override the preset's ACP server command
    acp_mode: str | None = None  # session mode to select after session/new (agent-specific id)
    acp_readonly_mode: str | None = None  # session mode for read-only runs (ask/review)

    pool: str | None = None
    units: int = 1
    requires: dict | None = None

    @property
    def profile_dir(self) -> Path:
        return home() / "profiles" / (self.preset or self.name) / self.profile


@dataclass
class Project:
    name: str
    path: Path
    test: str | None = None
    workers: list[str] | None = None  # allow-list; None = all enabled workers
    effort: str | None = None
    isolation: str = "worktree"  # worktree | none
    policy: dict | None = None  # per-project overrides: {safety: {...}, auto_merge: {...}}


@dataclass
class Config:
    raw: dict[str, Any]
    workers: dict[str, Worker]
    providers: dict[str, dict[str, Any]]
    projects: dict[str, Project]

    @property
    def orchestrator(self) -> dict[str, Any]:
        return self.raw.get("orchestrator") or {"kind": "rules"}

    @property
    def rules(self) -> list[dict[str, Any]]:
        return self.raw.get("rules") or []

    @property
    def default_effort(self) -> str:
        return self.raw.get("default_effort", "standard")

    @property
    def judge(self) -> dict[str, Any]:
        return self.raw.get("judge") or {}

    def enabled_workers(self, project: Project | None = None) -> dict[str, Worker]:
        out = {k: w for k, w in self.workers.items() if w.enabled}
        if project and project.workers:
            out = {k: w for k, w in out.items() if k in project.workers}
        return out


def init_home(force: bool = False) -> Path:
    h = home()
    h.mkdir(parents=True, exist_ok=True)
    cfg = h / "config.yaml"
    if force or not cfg.exists():
        cfg.write_text(DEFAULT_CONFIG, encoding="utf-8")
    proj = h / "projects.yaml"
    if not proj.exists():
        proj.write_text("projects: {}\n", encoding="utf-8")
    return h


def _worker(name: str, d: dict[str, Any]) -> Worker:
    known = {f for f in Worker.__dataclass_fields__}
    unknown = set(d) - known
    if unknown:
        raise ValueError(f"worker {name}: unknown keys {sorted(unknown)}")
    w = Worker(name=name, **d)
    if w.requires is not None:
        from . import fleet, hardware
        if (w.type != "cli" or not isinstance(w.requires, dict) or not w.requires
                or set(w.requires) - {"system", "arch", "threads", "tool", "ram_gb", "gpus"}):
            raise ValueError(f"worker {name}: requires accepts local CLI hardware constraints only")
        tags = w.requires.copy()
        for key in ("ram_gb", "gpus"):
            fleet.integer(tags.pop(key, 0))
        hardware.constraints(**tags)
    if w.pool is not None:
        from .fleet import label
        label(w.pool)
    if type(w.units) is not int or not 1 <= w.units <= 128 or (not w.pool and w.units != 1):
        raise ValueError(f"worker {name}: use 1-128 units with a pool")
    if w.type not in ("cli", "api"):
        raise ValueError(f"worker {name}: type must be cli or api")
    if w.type == "cli" and not (w.preset or w.command or (w.transport == "acp" and w.acp_command)):
        raise ValueError(f"worker {name}: cli workers need a preset or command")
    if w.type == "cli" and w.preset and w.preset not in presets.PRESETS:
        raise ValueError(f"worker {name}: unknown preset {w.preset!r}; choose from {sorted(presets.PRESETS)}")
    if w.transport not in ("print", "acp"):
        raise ValueError(f"worker {name}: transport must be print or acp")
    if w.transport == "acp":
        if w.type != "cli":
            raise ValueError(f"worker {name}: transport acp is only for cli workers")
        if w.preset == "claude":
            raise ValueError(f"worker {name}: Claude Code has no ACP server of its own; the ACP adapters for it "
                             "use the Agent SDK, which Anthropic does not allow with a subscription sign-in. "
                             "Use transport: print")
        if not (w.acp_command or presets.PRESETS.get(w.preset or "", {}).get("acp_command")):
            raise ValueError(f"worker {name}: preset {w.preset!r} has no ACP server; set acp_command or use transport: print")
    if w.type == "api" and not (w.provider and w.model):
        raise ValueError(f"worker {name}: api workers need provider and model")
    return w


def load() -> Config:
    h = home()
    cfg_path = h / "config.yaml"
    if not cfg_path.exists():
        init_home()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    workers = {n: _worker(n, d or {}) for n, d in (raw.get("workers") or {}).items()}
    providers = raw.get("providers") or {}
    for w in workers.values():
        if w.type == "api" and w.provider not in providers:
            raise ValueError(f"worker {w.name}: provider {w.provider!r} is not defined under providers")
    projects = load_projects()
    return Config(raw=raw, workers=workers, providers=providers, projects=projects)


def load_projects() -> dict[str, Project]:
    p = home() / "projects.yaml"
    if not p.exists():
        return {}
    data = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("projects") or {}
    out = {}
    for name, d in data.items():
        d = dict(d)
        d["path"] = Path(d["path"]).expanduser()
        out[name] = Project(name=name, **d)
    return out


def save_projects(projects: dict[str, Project]) -> None:
    data = {}
    for name, p in projects.items():
        d: dict[str, Any] = {"path": str(p.path)}
        if p.test:
            d["test"] = p.test
        if p.workers:
            d["workers"] = p.workers
        if p.effort:
            d["effort"] = p.effort
        if p.isolation != "worktree":
            d["isolation"] = p.isolation
        if p.policy:
            d["policy"] = p.policy
        data[name] = d
    home().mkdir(parents=True, exist_ok=True)
    (home() / "projects.yaml").write_text(yaml.safe_dump({"projects": data}, sort_keys=True), encoding="utf-8")
