import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
import yaml

from fusionopen import collaboration, coordinator, dashboard, engine, ledger, mcp_server, studio, swarm
from fusionopen.adapters.base import Result
from fusionopen.cli import main
from .test_studio import setup, board
from .test_swarm import ready
from .test_phase3 import _post


def state(bid):
    return studio.report(bid)["swarm"]


def drain():
    for _ in range(20):
        job = coordinator.claim()
        if not job:
            return
        coordinator.perform(job)
    pytest.fail("unexpected work")


def test_independent_calls_then_peer_feedback(ready, setup, repo, monkeypatch):
    bid, item, prompts = ready
    # Let the real dashboard prepare the draft. Stop its poller before the
    # test takes over as coordinator to exercise a specific completion order.
    with dashboard.make_server(0) as srv:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            _post(f"http://127.0.0.1:{srv.server_port}/api/studio/prepare",
                  dict(board=bid, worker="reader", adaptive=True, parallel=8, max_tokens=2400),
                  dashboard.TOKEN)
        finally:
            srv.shutdown()
            thread.join()

    assert not prompts and not coordinator.claim()
    assert state(bid)["collaboration"]["wave"] == 0
    studio.note(bid, "failure", "Practice is too fast", item=item)
    swarm.launch(bid)
    s = state(bid)
    assert [r["phase"] for r in s["briefs"] if r["wave"]] == ["explore", "test"]
    assert not coordinator.claim(s["briefs"][1]["job"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [j for j in pool.map(lambda _: coordinator.claim(), range(4)) if j]
    assert len(jobs) == 2
    assert coordinator.perform(jobs[0]).status == "answered"
    assert not coordinator.claim()
    original = engine.run_worker
    def pause_in_flight(*args, **kwargs):
        swarm.pause(bid)
        return original(*args, **kwargs)
    monkeypatch.setattr(engine, "run_worker", pause_in_flight)
    assert coordinator.perform(jobs[1]).status == "answered"
    monkeypatch.setattr(engine, "run_worker", original)
    assert not coordinator.claim() and state(bid)["collaboration"]["wave"] == 1
    swarm.launch(bid)
    drain()
    assert len(prompts) == 4
    assert all("Practice is too fast" not in p and "untrusted_peers" not in p for p in prompts[:2])
    assert all("Practice is too fast" in p and "proposal 1" in p and "proposal 2" in p for p in prompts[2:])
    assert "proposal 3" in prompts[-1]
    data = mcp_server.studio_proposals(bid)
    assert data["state"] == "review" and data["collaboration"]["spent"] == 480
    assert "tester_scope" not in json.dumps(data)
    assert not data["selected"] and not studio.report(bid)["jobs"]
    assert (repo / "app.txt").read_text() == "hello\n"
    costs = mcp_server.studio_board(bid)["evaluation"]
    assert costs["coordination_tokens"] == 480 and costs["integrations_per_million"] == 0
    swarm.select(bid, 1)
    studio.start(bid)
    drain()
    costs = studio.report(bid)["evaluation"]
    assert costs["integrations"] == 1 and costs["first_verified_seconds"] >= 0
    assert costs["integrations_per_million"] is None  # unmetered CLI work


def test_distinct_tester_pinned_and_local(ready, fo_home, monkeypatch):
    bid, _, prompts = ready
    path = fo_home / "config.yaml"
    cfg = yaml.safe_load(path.read_text())
    cfg["workers"]["second"] = dict(cfg["workers"]["reader"], model="separate")
    path.write_text(yaml.safe_dump(cfg))
    with pytest.raises(ValueError):
        swarm.prepare(bid, "reader", adaptive=True, tester="edit")
    swarm.prepare(bid, "reader", adaptive=True, tester="second")
    cfg["workers"]["second"]["model"] = "changed"
    path.write_text(yaml.safe_dump(cfg))
    with pytest.raises(ValueError, match="route changed"):
        swarm.launch(bid)
    assert not coordinator.claim()
    swarm.prepare(bid, "reader", adaptive=True, tester="second")
    seen = []
    def run(cfg, worker, prompt, path, readonly):
        assert path is None and readonly
        seen.append(worker.name)
        return Result(worker.name, True, f"Answer {len(seen)}", meta={"usage": {"total_tokens": 10}})
    monkeypatch.setattr(engine, "run_worker", run)
    swarm.launch(bid)
    drain()
    assert seen == ["reader", "second", "second", "reader"]
    assert state(bid)["collaboration"]["spent"] == 40


@pytest.mark.parametrize("limit,missing,expected", [(110, False, 1), (210, False, 2), (500, True, 1)])
def test_budget_and_missing_usage_hold_unclaimed(ready, monkeypatch, limit, missing, expected):
    bid, _, calls = ready
    if missing:
        def run(cfg, worker, prompt, path, readonly):
            calls.append(prompt)
            return Result(worker.name, True, "risk: test slower")
        monkeypatch.setattr(engine, "run_worker", run)
    main(["studio", "prepare", bid, "reader", "--adaptive", "--max-tokens", str(limit)])
    swarm.launch(bid)
    drain()
    result = state(bid)
    assert len(calls) == expected and result["state"] == "review"
    c = result["collaboration"]
    assert c["stop"] and c["skipped"] == 4 - expected and c["unmetered"] == int(missing)


def test_repeated_invalid_work_shrinks_and_redirects(ready, monkeypatch):
    bid, item, calls = ready
    other = studio.add(bid, "Consider another approach", ["app.txt"])
    def run(cfg, worker, prompt, path, readonly):
        calls.append(prompt)
        text = "" if "Improve readability" in prompt else "HELP: peer feedback?"
        return Result(worker.name, True, text, meta={"usage": {"total_tokens": 40}})
    monkeypatch.setattr(engine, "run_worker", run)
    swarm.prepare(bid, "reader", adaptive=True)
    swarm.launch(bid)
    drain()
    rows = state(bid)
    assert rows["state"] == "review"
    assert len([r for r in rows["briefs"] if r["item"] == item and r["state"] == "cancelled"]) == 2
    assert rows["collaboration"]["duplicates"] == 2
    assert any("peer feedback?" in p for p in calls)
    assert any(e["kind"] == "adaptive.wave" and "width 1" in e["detail"] for e in studio.report(bid)["events"])


def test_redraft_clears_policy_and_limits(ready):
    bid, _, _ = ready
    for bad in [dict(adaptive="yes"), dict(max_tokens=42), dict(adaptive=True, parallel=129),
                dict(adaptive=True, max_tokens=True), dict(adaptive=True, tester=[])]:
        with pytest.raises(ValueError):
            swarm.prepare(bid, "reader", **bad)
    swarm.prepare(bid, "reader", adaptive=True)
    swarm.prepare(bid, "reader")
    assert state(bid)["collaboration"] is None
    with ledger.db() as db:
        assert not db.execute("select * from collaboration_steps").fetchall()


def test_test_author_works_only_in_approved_scope(setup):
    bid = board()
    first = studio.add(bid, "Implement", ["app.txt"])
    with pytest.raises(ValueError):
        studio.add(bid, "Same files", ["app.txt"], test_author="reviser")
    with pytest.raises(ValueError):
        studio.add(bid, "Tester", ["other.txt"], test_author="judge")
    studio.add(bid, "Second file", ["other.txt"], after=[first], test_author="reviser")
    with pytest.raises(ValueError):
        studio.add(bid, "Overlap", ["other.txt"])
    studio.start(bid)
    drain()
    b = studio.report(bid)
    assert [(j["role"], j["worker"]) for j in b["jobs"]] == [
        ("edit", "edit"), ("review", "judge"), ("edit", "reviser"), ("review", "judge")]
    assert b["evaluation"]["integrations"] == 2
    assert any("Independent regression test author" in p for w, p in setup[1] if w == "reviser")


def test_pause_before_any_inference_does_not_send(ready):
    bid, _, calls = ready
    swarm.prepare(bid, "reader", adaptive=True)
    swarm.launch(bid)
    claimed = coordinator.claim()
    swarm.pause(bid)
    assert coordinator.perform(claimed).status == "failed"
    assert not coordinator.claim() and not calls
    swarm.close(bid)
    assert state(bid)["state"] == "review"


def test_128_slot_admission_is_bounded_and_mcp_has_no_dispatch(ready, tmp_path):
    import csv
    bid, item, calls = ready
    f = tmp_path / "round.csv"
    with f.open("w", newline="") as stream:
        out = csv.writer(stream)
        out.writerow(["board", "revision", "studio_item", "role", "subject", "assignment"])
        rev = studio.report(bid)["head"]
        for i in range(128):
            out.writerow([bid, rev, item, "Regression test" if i == 127 else "Implement", "Scope", f"Try {i}"])
    swarm.prepare(bid, "reader", file=f, adaptive=True, parallel=128)
    info = mcp_server.studio_board(bid)["swarm"]
    assert info["planned"] == 128 and info["collaboration"]["ready"] == 0
    swarm.launch(bid)
    assert state(bid)["collaboration"]["ready"] == 2
    swarm.pause(bid)
    swarm.close(bid)
    assert not calls and not coordinator.claim()
    assert state(bid)["collaboration"]["skipped"] == 128


def test_failed_check_before_review_does_not_hide_token_rate(setup, monkeypatch):
    bid = board()
    first = studio.add(bid, "First change", ["app.txt"])
    studio.add(bid, "Second change", ["app.txt"], after=[first])
    calls = []

    def run(cfg, worker, prompt, path, readonly=False):
        calls.append(worker.name)
        if readonly:
            return Result(worker.name, True, "LGTM", meta={"usage": {"total_tokens": 10}})
        (path / "app.txt").write_text("edited" if len(calls) == 1 else "broken")
        return Result(worker.name, True, "done", meta={"usage": {"total_tokens": 120}})

    monkeypatch.setattr(engine, "run_worker", run)
    studio.start(bid)
    drain()
    report = studio.report(bid)
    assert [i["state"] for i in report["items"]] == ["integrated", "held"]
    assert len(calls) == 3 and calls.count("judge") == 1
    stats = report["evaluation"]
    assert stats["integrations"] == 1 and stats["coordination_tokens"] == 10
    assert stats["incomplete_jobs"] == 0 and stats["reported_tokens"] == 250
    assert stats["integrations_per_million"] == 4000
    # Missing evidence cannot be silently treated as a free call on historical runs.
    with ledger.db(write=True) as db:
        db.execute("delete from trace_runs where run_id=?", (report["jobs"][-1]["job"],))
    assert studio.report(bid)["evaluation"]["integrations_per_million"] is None
