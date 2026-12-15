import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from fusionopen import config, engine, ledger, orchestrator, worktree
from fusionopen.adapters import cli_agent
from fusionopen.cli import main

from .conftest import write_config


def cli_worker(cmd, tier="strong"):
    return {"type": "cli", "command": cmd + ["{prompt}"], "tier": tier, "enabled": True}


def test_default_config_loads(fo_home):
    cfg = config.load()
    assert cfg.orchestrator["kind"] == "rules"
    assert "claude" in cfg.workers and cfg.workers["claude"].type == "cli"


@pytest.mark.parametrize("task,kind", [
    ("What does the auth module do?", "ask"),
    ("Review my changes in the parser", "review"),
    ("Fix the flaky login test", "code"),
    ("explain the build", "ask"),
    ("Can you implement a new inventory system in my game?", "code"),
    ("Could you please fix the save bug?", "code"),
    ("Can you explain how to implement inventory?", "ask"),
    ("Would you review my changes?", "review"),
    ("Can this be fixed?", "ask"),
])
def test_classify(task, kind):
    assert orchestrator.classify(task) == kind


def test_codex_sandbox_modes(fo_home):
    worker = config.load().workers["codex"]
    for readonly, mode in [(False, "workspace-write"), (True, "read-only")]:
        cmd = cli_agent.build_command(worker, "do it", readonly=readonly)
        assert cmd[:4] == ["codex", "exec", "--sandbox", mode]
        assert "--full-auto" not in cmd


def test_claude_preset_uses_profile_dir_and_never_reads_tokens(fo_home):
    w = config.load().workers["claude"]
    env = cli_agent.build_env(w)
    assert env["CLAUDE_CONFIG_DIR"] == str(w.profile_dir)
    cmd = cli_agent.build_command(w, "do it")
    assert cmd[:3] == ["claude", "-p", "do it"]


def test_opencode_drops_empty_model_flag(fo_home):
    w = config.Worker(name="oc", type="cli", preset="opencode")
    assert "-m" not in cli_agent.build_command(w, "x")


def test_rules_plan_skips_disabled_and_api_for_code(fo_home, fake_agents):
    write_config(fo_home, {
        "a": cli_worker(fake_agents["edit"], "cheap"),
        "m": {"type": "api", "provider": "local", "model": "x", "enabled": True},
        "off": dict(cli_worker(fake_agents["edit"]), enabled=False),
    }, rules=[{"when": {"kind": "code"}, "pattern": "cascade", "workers": ["m", "off", "a"]}])
    plan = orchestrator.make_plan(config.load(), "add a feature", None, effort="high")
    assert plan.workers == ["a"]
    assert set(plan.skipped) == {"m", "off"}


def test_cascade_escalates_then_accept_merges(fo_home, fake_agents, repo):
    write_config(fo_home, {
        "cheap": cli_worker(fake_agents["noop"], "cheap"),
        "limited": cli_worker(fake_agents["limit"]),
        "strong": cli_worker(fake_agents["edit"]),
    }, rules=[{"when": {"kind": "code"}, "pattern": "cascade", "workers": ["cheap", "limited", "strong"]}])
    main(["project", "add", str(repo), "--name", "demo", "--test", "git grep -q -F edited -- app.txt"])
    cfg = config.load()
    plan = orchestrator.make_plan(cfg, "append a line", cfg.projects["demo"], effort="high")
    out = engine.execute(cfg, plan, cfg.projects["demo"], "append a line")
    assert out.status == "ready" and out.winner == "strong"
    assert ledger.cooling("limited")  # usage limit noticed -> cooldown
    assert (repo / "app.txt").read_text() == "hello\n"  # user's checkout untouched
    assert "+edited" in worktree.diff(cfg.projects["demo"], out.branch)
    engine.accept(cfg, out.run_id)
    assert "edited" in (repo / "app.txt").read_text()
    # losing attempts left no branches behind
    branches = __import__("subprocess").run(["git", "-C", str(repo), "branch"], capture_output=True, text=True).stdout
    assert branches.count("fo/") == 1


def test_single_fails_over_only_on_errors(fo_home, fake_agents, repo):
    write_config(fo_home, {
        "first": cli_worker(fake_agents["noop"]),
        "second": cli_worker(fake_agents["edit"]),
    }, rules=[{"when": {"kind": "code"}, "pattern": "single", "workers": ["first", "second"]}])
    main(["project", "add", str(repo), "--name", "demo"])
    cfg = config.load()
    plan = orchestrator.make_plan(cfg, "change it", cfg.projects["demo"], effort="standard")
    out = engine.execute(cfg, plan, cfg.projects["demo"], "change it")
    assert out.status == "failed"  # single doesn't escalate on a no-op, only on a worker error


def test_ask_is_readonly(fo_home, fake_agents, repo):
    write_config(fo_home, {"a": dict(cli_worker(fake_agents["answer"]),
                                     readonly_command=fake_agents["answer"] + ["{prompt}"])},
                 rules=[{"when": {"kind": "ask"}, "pattern": "single", "workers": ["a"]}])
    main(["project", "add", str(repo), "--name", "demo"])
    cfg = config.load()
    plan = orchestrator.make_plan(cfg, "what is this?", cfg.projects["demo"])
    out = engine.execute(cfg, plan, cfg.projects["demo"], "what is this?")
    assert out.status == "answered" and out.summary.startswith("answer:")


class _Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        reply = {"kind": "code", "pattern": "cascade", "workers": ["b", "a"], "reason": "test"}
        content = json.dumps(reply) if "workers" in body["messages"][-1]["content"] else "hi"
        data = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def test_model_orchestrator_plans_via_api_worker(fo_home, fake_agents):
    srv = HTTPServer(("127.0.0.1", 0), _Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        write_config(fo_home, {
            "a": cli_worker(fake_agents["edit"], "cheap"),
            "b": cli_worker(fake_agents["edit"]),
            "planner": {"type": "api", "provider": "local", "model": "x", "enabled": True},
        }, extra={"orchestrator": {"kind": "model", "model": "planner"},
                  "providers": {"local": {"base_url": f"http://127.0.0.1:{srv.server_port}/v1"}}})
        plan = orchestrator.make_plan(config.load(), "refactor it", None)
        assert plan.orchestrator == "model:planner"
        assert plan.workers == ["b", "a"] and plan.pattern == "cascade"
    finally:
        srv.shutdown()


def test_model_orchestrator_falls_back_to_rules(fo_home, fake_agents):
    write_config(fo_home, {
        "a": cli_worker(fake_agents["edit"]),
        "planner": {"type": "api", "provider": "local", "model": "x", "enabled": True},
    }, rules=[{"when": {"kind": "code"}, "workers": ["a"]}],
       extra={"orchestrator": {"kind": "model", "model": "planner"},
              "providers": {"local": {"base_url": "http://127.0.0.1:9/v1"}}})
    plan = orchestrator.make_plan(config.load(), "refactor it", None)
    assert plan.orchestrator.startswith("rules (planner fell back")
    assert plan.workers == ["a"]


def test_explicit_workers_from_lead_agent(fo_home, fake_agents):
    write_config(fo_home, {"a": cli_worker(fake_agents["edit"]), "b": cli_worker(fake_agents["edit"])})
    plan = orchestrator.make_plan(config.load(), "do x", None, workers=["b"], pattern="single")
    assert plan.orchestrator == "explicit" and plan.workers == ["b"]


def test_mcp_server_imports_and_lists(fo_home):
    from fusionopen import mcp_server
    assert mcp_server.list_projects() == []
    assert any(w["name"] == "claude" for w in mcp_server.list_workers())


def test_resolve_uses_full_path_from_path_lookup():
    import sys
    from pathlib import Path
    from fusionopen.adapters import cli_agent
    assert cli_agent.resolve(["definitely-not-a-real-cli-xyz", "-p", "x"]) is None
    assert cli_agent.resolve([]) is None
    exe = Path(sys.executable)
    out = cli_agent.resolve([exe.name, "--version"])
    if out is not None:  # python may not be on PATH under its exact name
        assert Path(out[0]).is_absolute() and out[1:] == ["--version"]
