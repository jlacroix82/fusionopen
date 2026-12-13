import datetime as dt
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from fusionopen import (config, coordinator as queue, dashboard, engine, inventory, ledger,
                        mcp_server, objectives, schedule, worktree)
from fusionopen.cli import main
from fusionopen.orchestrator import make_plan

from .conftest import write_config


def cli(cmd):
    return {"type": "cli", "command": cmd + ["{prompt}"]}


@pytest.fixture
def lab(fo_home, fake_agents, repo):
    write_config(fo_home, {name: cli(fake_agents[name]) for name in
                           ("edit", "reviser", "noop", "bigedit", "limit", "secret", "lgtm", "critic")})
    main(["project", "add", str(repo), "--name", "demo", "--auto-merge",
          "--test", f'''"{sys.executable}" -c "assert 'edited' in open('app.txt').read()"'''])
    return config.load()


def create(**kw):
    args = dict(goal="Improve the demo", criteria="Edits verified", steps=["First", "Second"],
                project="demo", lead="edit", mode="batch", budget=2)
    return objectives.create(**(args | kw))


def submit(cfg, key=None, task="add a line", **kw):
    p = cfg.projects["demo"]
    return queue.submit(cfg, make_plan(cfg, task, p, workers=["edit"]), p, task, key=key, **kw)


def test_concurrent_submission_claim_and_recovery(lab):
    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = list(pool.map(lambda _: submit(lab, "same"), range(12)))
        assert len(set(ids)) == 1
        jobs = list(pool.map(lambda _: queue.claim(), range(12)))
    assert len([j for j in jobs if j]) == 1
    rid = ids[0]
    assert queue.get(rid)["state"] == "running"
    with pytest.raises(ValueError, match="different"):
        submit(lab, "same", "different")
    with pytest.raises(ValueError):
        queue.retire(rid)
    with ledger.db() as con:
        con.execute("update jobs set heartbeat=1")
    next_id = submit(lab)
    assert queue.claim() is None
    assert queue.get(rid)["state"] == "uncertain"
    queue.retire(rid)
    with pytest.raises(RuntimeError, match="no longer active"):
        queue.perform(next(j for j in jobs if j))
    ledger.update_run(rid, status="ready")
    assert ledger.get_run(rid)["status"] == "interrupted"
    assert queue.claim()["id"] == next_id


def test_pause_priority_and_revocation(lab):
    first = submit(lab)
    second = submit(lab, priority=3)
    queue.pause(True)
    assert not queue.claim()
    queue.pause(False)
    job = queue.claim()
    assert job["id"] == second
    queue.cancel(first)
    lab.projects["demo"].workers = ["noop"]
    config.save_projects(lab.projects)
    assert queue.perform(job).status == "failed"
    assert not ledger.get_run(second)["attempts"]
    assert not queue.claim()


def test_schedule_duplicate_occurrences_across_restarts(lab):
    queue.pause(True)
    item = schedule.add("* * * * *", "edit the app", "demo")
    now = dt.datetime(2026, 12, 10)
    assert schedule.Scheduler().tick(now) == [item["id"]]
    assert not schedule.Scheduler().tick(now)
    assert not schedule.Scheduler().tick(now + dt.timedelta(minutes=1))
    assert len(queue.snapshot()["jobs"]) == 1


def test_mcp_returns_before_execution_and_keeps_id(lab):
    one = mcp_server.submit_task("edit app", "request", "demo", ["edit"])
    two = mcp_server.submit_task("edit app", "request", "demo", ["edit"])
    assert one == two and one["state"] == "queued"
    assert "owner" not in one and "scope" not in one
    main(["coordinator", "--once"])
    assert mcp_server.task_status(one["id"])["status"] == "merged"  # legacy per-project policy


def test_batch_chains_commits_without_merging(lab):
    oid = create(request_key="one", steps=["One", "Two", "Three"])
    assert create(request_key="one", steps=["One", "Two", "Three"]) == oid
    assert not queue.claim()
    first = objectives.start(oid)
    with pytest.raises(ValueError):
        objectives.start(oid)
    job = queue.claim()
    assert job["id"] == first
    objectives.pause(oid, True)
    out = queue.perform(job)
    assert out.status == "checkpoint"
    assert not ledger.inbox() and not queue.claim()
    with pytest.raises(RuntimeError):
        engine.discard(lab, first)
    objectives.pause(oid, False)
    second = queue.claim()
    assert second["parent"] == queue.get(first)["revision"]
    out = queue.perform(second)
    assert out.status == "ready" and not queue.claim()
    assert len(ledger.inbox()) == 1
    app = lab.projects["demo"].path / "app.txt"
    assert app.read_text() == "hello\n"
    engine.accept(lab, out.run_id)
    assert app.read_text().count("edited") == 2
    assert objectives.listing()[0]["state"] == "draft"
    objectives.start(oid)
    final = queue.perform(queue.claim())
    assert final.status == "ready"
    engine.accept(lab, final.run_id)
    assert app.read_text().count("edited") == 3
    assert objectives.listing()[0]["state"] == "complete"
    docs = mcp_server.objective_handoff(oid)
    assert "3 of 3" in docs["STATE.md"] and "All approved" in docs["HANDOFF.md"]
    mcp_server.propose_milestone(oid, "Fourth")
    assert not queue.claim()
    with pytest.raises(ValueError):
        objectives.decide_proposal(oid, "different", True)
    objectives.decide_proposal(oid, "Fourth", True)
    assert not queue.claim() and objectives.listing()[0]["state"] == "draft"


def test_rescue_preserves_edits_and_returns_to_lead(lab):
    lab.projects["demo"].test = f'''"{sys.executable}" -c "assert 'x' in open('app.txt').read()"'''
    config.save_projects(lab.projects)
    oid = create(partner="bigedit", reviewer="lgtm")
    first = objectives.start(oid)
    assert queue.perform(queue.claim()).status == "checkpoint"
    run = ledger.get_run(first)
    assert [a["role"] for a in run["attempts"]] == ["draft", "repair", "rescue", "critique"]
    assert [c["passed"] for c in run["checks"]] == [0, 0, 1]
    assert len({c["revision"] for c in run["checks"]}) == 3
    assert worktree.diff(lab.projects["demo"], run["branch"]).count("+edited") == 3
    out = queue.perform(queue.claim())
    assert out.status == "ready" and out.winner == "edit"
    assert [a["role"] for a in ledger.get_run(out.run_id)["attempts"]] == ["draft", "critique"]


@pytest.mark.parametrize("lead,reviewer", [("noop", None), ("secret", None), ("limit", None), ("edit", "critic")])
def test_no_escalation_or_continuation_without_evidence(lab, lead, reviewer):
    oid = create(lead=lead, partner="bigedit", reviewer=reviewer)
    rid = objectives.start(oid)
    assert queue.perform(queue.claim()).status == "held"
    assert "rescue" not in [a["role"] for a in ledger.get_run(rid)["attempts"]]
    assert not queue.claim() and not ledger.inbox()
    assert objectives.listing()[0]["state"] == "attention"
    with pytest.raises(RuntimeError):
        engine.accept(lab, rid, force=True)


def test_supervised_review_is_bound_to_tested_sha(lab):
    oid = create(mode="supervised")
    rid = objectives.start(oid)
    outcome = queue.perform(queue.claim())
    assert outcome.status == "ready" and not queue.claim()
    p = lab.projects["demo"]
    subprocess.run(["git", "-C", str(p.path), "branch", "-f", outcome.branch, "HEAD"], check=True)
    with pytest.raises(RuntimeError, match="candidate"):
        engine.accept(lab, rid, force=True)
    assert objectives.listing()[0]["state"] == "review"


def test_inventory_labels_do_not_enable_workers(fo_home):
    before = dashboard.state()["workers"]
    pool = inventory.save("GPU cluster", ["pool"])
    child = inventory.save("GPU 1", ["compute", "inference"], parent=pool)
    with pytest.raises(ValueError):
        inventory.save("GPU cluster", ["pool"], parent=child, id=pool)
    with pytest.raises(ValueError):
        inventory.save("gpu 1", ["storage"])
    inventory.remove(pool)
    assert inventory.listing()[0]["parent"] is None
    assert before == dashboard.state()["workers"]


def test_api_planner_only_suggests_after_merge(lab, fo_home, monkeypatch):
    import yaml
    from fusionopen.adapters import api_model, Result

    path = fo_home / "config.yaml"
    raw = yaml.safe_load(path.read_text())
    raw["workers"]["planner"] = {"type": "api", "provider": "local", "model": "local"}
    path.write_text(yaml.safe_dump(raw))
    calls = []

    def answer(cfg, worker, prompt, **kwargs):
        calls.append(prompt)
        return Result("planner", True, '{"step":"Add a regression test"}')

    monkeypatch.setattr(api_model, "complete", answer)
    oid = create(planner="planner", steps=["First"])
    rid = objectives.start(oid)
    queue.perform(queue.claim())
    assert not queue.claim() and not calls
    engine.accept(config.load(), rid)
    assert objectives.listing()[0]["state"] == "planning"
    result = queue.perform(queue.claim())
    assert result.status == "answered" and len(calls) == 1
    assert "First" in calls[0] and "edited" not in calls[0] and "app.txt" not in calls[0]
    assert objectives.listing()[0]["proposal"] == "Add a regression test"
    assert not queue.claim()
    objectives.decide_proposal(oid, "Add a regression test", False)
    assert not objectives.listing()[0]["proposal"] and not queue.claim()


def test_duplicate_request_looks_up_receipt_before_planning(lab):
    rid = queue.request(lab, "add a line", "demo", key="p1", workers=["edit"])
    lab.workers["edit"].enabled = False
    assert queue.request(lab, "add a line", "demo", key="p1", workers=["edit"]) == rid
    with pytest.raises(ValueError, match="different job"):
        queue.request(lab, "add a line", "demo", key="p1", workers=["noop"])


def test_external_lead_can_draft_but_cannot_start_an_objective(lab):
    args = ("Improve controls", "demo", "Controller test passes", ["Add jump"], "edit", "demo-1")
    draft = mcp_server.draft_objective(*args)
    assert draft == mcp_server.draft_objective(*args)
    assert draft["state"] == "draft"
    assert draft["objective_id"] == mcp_server.list_objectives()[0]["id"]
    assert not queue.snapshot()["jobs"] and not queue.claim()


def test_dirty_main_and_changed_policy_block_merge(lab):
    oid = create(steps=["First"])
    rid = objectives.start(oid)
    assert queue.perform(queue.claim()).status == "ready"
    path = lab.projects["demo"].path / "app.txt"
    original = path.read_text()
    path.write_text("independent edit")
    with pytest.raises(RuntimeError, match="tracked changes"):
        engine.accept(lab, rid)
    assert path.read_text() == "independent edit"
    path.write_text(original)
    lab.projects["demo"].test = "a different check"
    with pytest.raises(RuntimeError, match="route changed"):
        engine.accept(lab, rid)
    assert ledger.inbox()[0]["id"] == rid


def test_old_ledger_can_be_opened_without_losing_history(fo_home):
    import sqlite3

    with sqlite3.connect(fo_home / "ledger.sqlite") as con:
        con.executescript(ledger.SCHEMA.split("create table if not exists objectives")[0])
        con.execute("insert into runs(id,project,status) values ('past','old','merged')")
    assert not queue.snapshot()["jobs"] and not objectives.listing()
    assert ledger.get_run("past")["status"] == "merged"


def planned_batch(fo_home, monkeypatch, steps=None):
    import yaml
    from fusionopen.adapters import api_model, Result

    path = fo_home / "config.yaml"
    raw = yaml.safe_load(path.read_text())
    raw["workers"]["planner"] = {"type": "api", "provider": "local", "model": "local"}
    path.write_text(yaml.safe_dump(raw))
    calls = []

    def answer(cfg, worker, prompt, **kwargs):
        calls.append(prompt)
        return Result("planner", True, '{"step":"Add a regression test"}')

    monkeypatch.setattr(api_model, "complete", answer)
    return create(planner="planner", steps=steps or ["First"], budget=3), calls


def test_generated_milestones_are_capped_reviewable_and_never_merge(lab, fo_home, monkeypatch):
    oid, calls = planned_batch(fo_home, monkeypatch)
    with pytest.raises(ValueError):
        objectives.start(oid, extra_steps=3)
    base = worktree.revision(lab.projects["demo"])
    objectives.start(oid, extra_steps=1, minutes=30)
    assert queue.perform(queue.claim()).status == "checkpoint"
    assert len(calls) == 1 and "app.txt" not in calls[0]
    second = queue.claim()
    assert second["task"] == "Add a regression test"
    out = queue.perform(second)
    assert out.status == "ready" and worktree.revision(lab.projects["demo"]) == base
    assert not queue.claim() and len(calls) == 1
    assert objectives.listing()[0]["continuation"]["reason"] == "step limit"
    engine.accept(config.load(), second["id"])
    assert not queue.claim() and objectives.listing()[0]["state"] == "complete"


def test_deadline_returns_last_verified_candidate(lab, fo_home, monkeypatch):
    oid, calls = planned_batch(fo_home, monkeypatch)
    first = objectives.start(oid, extra_steps=2)
    queue.perform(queue.claim())
    with ledger.db(write=True) as db:
        db.execute("update continuations set deadline=0")
    assert not queue.claim()
    assert ledger.inbox()[0]["id"] == first
    assert objectives.listing()[0]["state"] == "review"
    assert objectives.listing()[0]["continuation"]["reason"] == "time limit"
    assert objectives.listing()[0]["steps"] == ["First"]


def test_duplicate_planner_output_stops_cleanly(lab, fo_home, monkeypatch):
    oid, calls = planned_batch(fo_home, monkeypatch)
    objectives.start(oid, extra_steps=2)
    queue.perform(queue.claim())
    assert queue.perform(queue.claim()).status == "ready"
    assert not queue.claim() and len(calls) == 2
    assert objectives.listing()[0]["continuation"]["reason"] == "invalid or repeated suggestion"
