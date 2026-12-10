import json
import sys
from pathlib import Path

import pytest

from fusionopen import audit, config, engine, ledger, orchestrator, worktree
from fusionopen.adapters import run_worker
from fusionopen.adapters.acp_client import handshake, run_acp
from fusionopen.cli import main

from .conftest import ALWAYS_PASS, has_word, write_config

AGENT = str(Path(__file__).with_name("fake_acp_agent.py"))


def acp_worker(mode, **kw):
    return {"type": "cli", "transport": "acp", "acp_command": [sys.executable, AGENT, mode],
            "tier": "strong", "enabled": True, **kw}


def worker(name, mode, **kw):
    return config._worker(name, acp_worker(mode, **kw))


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "work"
    d.mkdir()
    (d / "app.txt").write_text("hello\n", encoding="utf-8")
    return d


def test_acp_edit_turn(fo_home, folder):
    res = run_acp(worker("a", "edit"), "append a line", folder)
    assert res.ok, res.output
    assert res.output == "done editing"
    assert (folder / "app.txt").read_text() == "hello\nedited\n"
    assert res.meta["stop_reason"] == "end_turn"
    assert res.meta["agent"] == "fake-agent 1.0"
    kinds = {c["kind"]: c["status"] for c in res.meta["tool_calls"]}
    assert kinds == {"read": "completed", "edit": "completed"}
    assert res.meta["permissions"][0] == {"kind": "edit", "title": "Edit app.txt", "allowed": True, "option": "yes"}


def test_acp_readonly_refuses_edits(fo_home, folder):
    res = run_acp(worker("a", "edit"), "what is in app.txt", folder, readonly=True)
    assert res.ok
    assert "not allowed" in res.output
    assert (folder / "app.txt").read_text() == "hello\n"
    assert res.meta["permissions"][0]["allowed"] is False


def test_acp_writes_stay_inside_workdir(fo_home, folder):
    res = run_acp(worker("a", "outside"), "escape", folder)
    assert "outside write refused" in res.output
    assert not (folder.parent / "escape.txt").exists()
    assert res.meta["refused_writes"]


def test_acp_usage_limit_is_noticed(fo_home, folder):
    res = run_acp(worker("a", "limit"), "x", folder)
    assert not res.ok and res.rate_limited
    assert "usage limit" in res.output


def test_acp_timeout_cancels(fo_home, folder):
    res = run_acp(worker("a", "hang", timeout=1), "x", folder)
    assert not res.ok and not res.rate_limited
    assert "timed out after 1s" in res.output
    assert res.meta["stop_reason"] == "timeout"


def test_acp_agent_crash_is_reported(fo_home, folder):
    res = run_acp(worker("a", "crash"), "x", folder)
    assert not res.ok
    assert "exited" in res.output


def test_acp_ignores_stdout_noise(fo_home, folder):
    res = run_acp(worker("a", "noisy"), "x", folder)
    assert res.ok, res.output


def test_acp_missing_binary(fo_home, folder):
    w = config._worker("a", {"type": "cli", "transport": "acp", "acp_command": ["no-such-agent-xyz", "acp"]})
    res = run_acp(w, "x", folder)
    assert not res.ok and "not installed" in res.output


def test_handshake_sends_no_prompt(fo_home):
    ok, detail = handshake(worker("a", "edit"))
    assert ok and "ACP v1" in detail and "fake-agent" in detail


def test_config_validation(fo_home):
    with pytest.raises(ValueError, match="Agent SDK"):
        config._worker("c", {"type": "cli", "preset": "claude", "transport": "acp"})
    with pytest.raises(ValueError, match="no ACP server"):
        config._worker("x", {"type": "cli", "preset": "codex", "transport": "acp"})
    with pytest.raises(ValueError, match="print or acp"):
        config._worker("x", {"type": "cli", "preset": "agy", "transport": "grpc"})
    with pytest.raises(ValueError, match="only for cli"):
        config._worker("x", {"type": "api", "provider": "local", "model": "m", "transport": "acp"})
    assert config._worker("g", {"type": "cli", "preset": "gemini", "transport": "acp"}).transport == "acp"
    # the default config's Antigravity worker talks ACP
    assert config.load().workers["antigravity"].transport == "acp"


def test_dispatch_uses_acp(fo_home, folder):
    cfg = config.load()
    res = run_worker(cfg, worker("a", "edit"), "x", folder)
    assert res.meta["transport"] == "acp"


def test_cascade_with_acp_worker_end_to_end(fo_home, fake_agents, repo):
    write_config(fo_home, {
        "limited": acp_worker("limit"),
        "acp": acp_worker("edit"),
    }, rules=[{"when": {"kind": "code"}, "pattern": "cascade", "workers": ["limited", "acp"]}])
    main(["project", "add", str(repo), "--name", "demo", "--test", has_word("edited")])
    cfg = config.load()
    plan = orchestrator.make_plan(cfg, "append a line", cfg.projects["demo"], effort="high")
    out = engine.execute(cfg, plan, cfg.projects["demo"], "append a line")
    assert out.status == "ready" and out.winner == "acp"
    assert ledger.cooling("limited")
    assert (repo / "app.txt").read_text() == "hello\n"
    assert "+edited" in worktree.diff(cfg.projects["demo"], out.branch)
    attempts = [r for r in audit.tail(50, out.run_id) if r["event"] == "attempt" and r["worker"] == "acp"]
    assert attempts[0]["transport"] == "acp" and attempts[0]["stop_reason"] == "end_turn"
    assert {c["kind"] for c in attempts[0]["tool_calls"]} == {"read", "edit"}


def test_doctor_shows_acp_handshake(fo_home, capsys):
    write_config(fo_home, {"acp": acp_worker("edit")})
    main(["doctor", "--no-probe"])
    assert "transport acp" in capsys.readouterr().out
    main(["doctor"])
    assert "ACP v1, fake-agent 1.0" in capsys.readouterr().out
