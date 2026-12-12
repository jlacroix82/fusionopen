"""Exercise failure paths with real worktrees and local stand-ins for agent CLIs."""

import subprocess
import sys

import pytest

from fusionopen import config, engine, ledger, orchestrator, worktree
from fusionopen.adapters import Result, api_model
from fusionopen.cli import main

from .conftest import write_config


def run(fo_home, repo, pattern, commands, *, test=None, auto_merge=False, judge=False):
    workers = {name: {"type": "cli", "command": cmd + ["{prompt}"]} for name, cmd in commands.items()}
    if judge:
        workers["judge"] = {"type": "api", "provider": "local", "model": "test"}
    write_config(fo_home, workers, extra={"judge": {"worker": "judge"}} if judge else None)
    args = ["project", "add", str(repo), "--name", "demo"]
    if test:
        args += ["--test", test]
    if auto_merge:
        args += ["--auto-merge"]
    main(args)
    cfg = config.load()
    project = cfg.projects["demo"]
    task = "add a line"
    plan = orchestrator.make_plan(cfg, task, project, pattern=pattern, workers=list(workers))
    return engine.execute(cfg, plan, project, task)


@pytest.mark.parametrize("ok,output", [(False, "offline"), (True, ""), (True, "ACCEPT if fixed")])
def test_missing_cascade_verdict_preserves_draft(fo_home, repo, fake_agents, monkeypatch, ok, output):
    monkeypatch.setattr(api_model, "complete", lambda *args: Result("judge", ok, output))
    out = run(fo_home, repo, "cascade", {"lead": fake_agents["edit"]}, judge=True,
              test=f'"{sys.executable}" -V', auto_merge=True)
    assert out.status == "blocked" and "judge" in out.summary
    assert "edited" in worktree.diff(config.load().projects["demo"], out.branch)
    assert (repo / "app.txt").read_text() == "hello\n"


@pytest.mark.parametrize("other_approves", [False, True])
def test_incomplete_review_blocks_even_with_auto_merge(fo_home, repo, fake_agents, other_approves):
    workers = {"lead": fake_agents["edit"], "offline": fake_agents["limit"]}
    if other_approves:
        workers["ok"] = fake_agents["lgtm"]
    out = run(fo_home, repo, "critique", workers, test=f'"{sys.executable}" -V', auto_merge=True)
    assert out.status == "blocked" and "offline" in out.summary
    assert "All reviewers: LGTM" not in out.summary
    assert "edited" in worktree.diff(config.load().projects["demo"], out.branch)
    assert ledger.inbox()[0]["id"] == out.run_id
    assert (repo / "app.txt").read_text() == "hello\n"
    with pytest.raises(RuntimeError, match="--force"):
        engine.accept(config.load(), out.run_id)


def test_empty_review_is_not_approval(fo_home, repo, fake_agents):
    out = run(fo_home, repo, "critique", {"lead": fake_agents["edit"], "silent": [sys.executable, "-c", "pass"]})
    assert out.status == "blocked" and "silent" in out.summary
    assert "LGTM" not in out.summary


def test_critique_requires_a_reviewer(fo_home, repo, fake_agents):
    out = run(fo_home, repo, "critique", {"lead": fake_agents["edit"]})
    assert out.status == "failed" and "reviewer" in out.summary
    assert not ledger.get_run(out.run_id)["attempts"]


@pytest.mark.parametrize("exit_code", [0, 1])
def test_revision_must_produce_a_change(fo_home, repo, fake_agents, exit_code):
    script = ("import sys\n"
              f"if 'Reviewers looked' in sys.argv[-1]: sys.exit({exit_code})\n"
              "open('app.txt', 'a').write('draft\\n')")
    out = run(fo_home, repo, "critique",
              {"lead": [sys.executable, "-c", script], "reviewer": fake_agents["critic"]})
    assert out.status == "blocked" and "revision" in out.summary
    assert "were applied" not in out.summary
    assert "+draft" in worktree.diff(config.load().projects["demo"], out.branch)


def test_fanout_excludes_empty_branch_without_tests(fo_home, repo, fake_agents):
    out = run(fo_home, repo, "fanout", {"empty": fake_agents["noop"], "real": fake_agents["edit"]})
    assert out.status == "ready" and out.winner == "real"
    assert "+edited" in worktree.diff(config.load().projects["demo"], out.branch)


def test_fanout_keeps_worker_commits_but_rejects_empty_commits(fo_home, repo):
    commit = "import subprocess\nsubprocess.run(['git', 'commit', '-qam', 'agent', '--allow-empty'], check=True)"
    edit = "open('app.txt', 'a').write('committed by worker\\n')\n"
    out = run(fo_home, repo, "fanout", {"empty": [sys.executable, "-c", commit],
                                        "real": [sys.executable, "-c", edit + commit]})
    assert out.status == "ready" and out.winner == "real"
    assert "+committed by worker" in worktree.diff(config.load().projects["demo"], out.branch)


@pytest.mark.parametrize("with_tests", [False, True])
def test_fanout_cannot_fall_back_to_noop(fo_home, repo, fake_agents, with_tests):
    commands = {"empty": fake_agents["noop"]}
    if with_tests:
        commands["rejected"] = fake_agents["edit"]
    test = f'"{sys.executable}" -c "raise SystemExit(1)"' if with_tests else None
    out = run(fo_home, repo, "fanout", commands, test=test)
    assert out.status == "failed" and not out.branch
    assert not ledger.inbox()
    assert not subprocess.check_output(["git", "-C", str(repo), "branch", "--list", "fo/*"])
