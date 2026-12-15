import subprocess

from fusionopen import audit, config, engine, ledger, orchestrator, policy
from fusionopen.cli import main

from .conftest import write_config


def cli(cmd, tier="strong", **kw):
    d = {"type": "cli", "command": cmd + ["{prompt}"], "readonly_command": cmd + ["{prompt}"],
         "tier": tier, "enabled": True}
    d.update(kw)
    return d


def _run(task, pattern, workers, effort="high"):
    cfg = config.load()
    plan = orchestrator.make_plan(cfg, task, cfg.projects["demo"], effort=effort, pattern=pattern, workers=workers)
    return cfg, engine.execute(cfg, plan, cfg.projects["demo"], task)


def test_critique_revises_with_reviewer_feedback(fo_home, fake_agents, repo):
    write_config(fo_home, {"impl": cli(fake_agents["reviser"]), "rev": cli(fake_agents["critic"]),
                           "ok": cli(fake_agents["lgtm"])})
    main(["project", "add", str(repo), "--name", "demo", "--test", "git grep -q -F revised -- app.txt"])
    cfg, out = _run("add a line", "critique", ["impl", "rev", "ok"])
    assert out.status == "ready" and out.winner == "impl"
    roles = [a["role"] for a in ledger.get_run(out.run_id)["attempts"]]
    assert roles.count("critique") == 2 and "revise" in roles
    assert "revised" in subprocess.run(["git", "-C", str(repo), "show", f"{out.branch}:app.txt"],
                                       capture_output=True, text=True).stdout


def test_critique_skips_revision_when_all_lgtm(fo_home, fake_agents, repo):
    write_config(fo_home, {"impl": cli(fake_agents["edit"]), "ok": cli(fake_agents["lgtm"])})
    main(["project", "add", str(repo), "--name", "demo"])
    cfg, out = _run("add a line", "critique", ["impl", "ok"])
    assert out.status == "ready" and "LGTM" in out.summary
    assert "revise" not in [a["role"] for a in ledger.get_run(out.run_id)["attempts"]]


def test_max_effort_plans_critique_with_api_reviewer(fo_home, fake_agents):
    write_config(fo_home, {"cheap": cli(fake_agents["edit"], tier="cheap"), "strong": cli(fake_agents["edit"]),
                           "judge": {"type": "api", "provider": "local", "model": "x", "enabled": True}},
                 rules=[{"when": {"kind": "code"}, "workers": ["cheap", "judge", "strong"]}])
    plan = orchestrator.make_plan(config.load(), "rewrite the parser", None, effort="max")
    assert plan.pattern == "critique"
    assert plan.workers[0] == "strong" and "judge" in plan.workers


def test_fanout_picks_smallest_passing_diff_and_cleans_up(fo_home, fake_agents, repo):
    write_config(fo_home, {"big": cli(fake_agents["bigedit"]), "small": cli(fake_agents["edit"]),
                           "none": cli(fake_agents["noop"])})
    main(["project", "add", str(repo), "--name", "demo", "--test", "git grep -q -F edited -- app.txt"])
    cfg, out = _run("add a line", "fanout", ["big", "small", "none"])
    assert out.status == "ready" and out.winner == "small"
    branches = subprocess.run(["git", "-C", str(repo), "branch"], capture_output=True, text=True).stdout
    assert branches.count("fo/") == 1
    assert any(r["event"] == "fanout_winner" for r in audit.tail(run_id=out.run_id))


def test_hard_floor_blocks_protected_paths(fo_home, fake_agents, repo):
    write_config(fo_home, {"bad": cli(fake_agents["secret"])})
    main(["project", "add", str(repo), "--name", "demo"])
    cfg, out = _run("add a line", "single", ["bad"])
    assert out.status == "blocked" and ".env" in out.summary
    assert [r["id"] for r in ledger.inbox()] == [out.run_id]
    try:
        engine.accept(cfg, out.run_id)
        raise AssertionError("blocked run should not merge without force")
    except RuntimeError as e:
        assert "--force" in str(e)
    engine.accept(cfg, out.run_id, force=True)
    assert (repo / ".env").exists()


def test_auto_merge_small_tested_diff(fo_home, fake_agents, repo):
    write_config(fo_home, {"w": cli(fake_agents["edit"])})
    main(["project", "add", str(repo), "--name", "demo", "--test", "git grep -q -F edited -- app.txt", "--auto-merge"])
    cfg, out = _run("add a line", "single", ["w"])
    assert out.status == "merged" and "auto-merged" in out.summary
    assert "edited" in (repo / "app.txt").read_text()


def test_auto_merge_respects_size_limit(fo_home, fake_agents, repo):
    write_config(fo_home, {"w": cli(fake_agents["bigedit"])})
    main(["project", "add", str(repo), "--name", "demo", "--test", "git grep -q -F edited -- app.txt", "--auto-merge"])
    projects = config.load_projects()
    projects["demo"].policy["auto_merge"]["max_changed_lines"] = 10
    config.save_projects(projects)
    cfg, out = _run("add lines", "single", ["w"])
    assert out.status == "ready"


def test_breaker_disables_auto_merge(fo_home, fake_agents, repo, monkeypatch):
    write_config(fo_home, {"w": cli(fake_agents["edit"]),
                           "rv": {"type": "api", "provider": "local", "model": "x", "enabled": True}})
    main(["project", "add", str(repo), "--name", "demo", "--test", "git grep -q -F edited -- app.txt", "--auto-merge", "--reviewer", "rv"])
    from fusionopen.adapters import api_model
    from fusionopen.adapters.base import Result
    monkeypatch.setattr(api_model, "complete", lambda cfg, w, p, system=None: Result("rv", True, "REJECT: no"))
    for _ in range(3):
        cfg, out = _run("add a line", "single", ["w"])
        assert out.status == "ready"
    p = config.load().projects["demo"]
    assert policy.breaker_count(p) == 3
    merge, why = policy.auto_merge_decision(config.load(), p, out.branch, "x", True)
    assert not merge and "circuit breaker" in why
    policy.reset_breaker(p)
    assert policy.breaker_count(p) == 0


def test_audit_records_lifecycle(fo_home, fake_agents, repo):
    write_config(fo_home, {"w": cli(fake_agents["edit"])})
    main(["project", "add", str(repo), "--name", "demo"])
    cfg, out = _run("add a line", "single", ["w"])
    engine.accept(cfg, out.run_id)
    events = [r["event"] for r in audit.tail(run_id=out.run_id)]
    assert events[0] == "run_started" and "attempt" in events and "ready" in events and events[-1] == "merged"
