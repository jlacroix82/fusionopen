import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from fusionopen import (briefing, cluster, config, coordinator as queue, dashboard, engine, ledger,
                        mcp_server, studio, team)
from fusionopen.adapters.base import Result
from fusionopen.cli import main
from fusionopen.orchestrator import Plan
from .conftest import write_config


@pytest.fixture
def setup(fo_home, repo, fake_agents, monkeypatch):
    write_config(fo_home, {
        **{n: {"type": "cli", "command": fake_agents[n] + ["{prompt}"]}
           for n in ("edit", "reviser", "secret", "limit")},
        "judge": {"type": "cli", "command": fake_agents["noop"],
                  "readonly_command": fake_agents["lgtm"] + ["{prompt}"]},
        "scout": {"type": "api", "provider": "local", "model": "fake"},
    })
    main(["project", "add", str(repo), "--name", "demo", "--auto-merge",
          "--test", f'"{sys.executable}" -c "assert \'edited\' in open(\'app.txt\').read()"'])
    replies, prompts = [], []
    original = engine.run_worker

    def run(cfg, worker, prompt, path, readonly=False):
        prompts.append((worker.name, prompt))
        if worker.name in ("judge", "scout"):
            assert readonly and not list(path.iterdir())
            if replies:
                return Result(worker.name, True, replies.pop(0), meta={"usage": {"total_tokens": 11}})
        if worker.name == "reviser" and "Task:\nSecond file" in prompt:
            (path / "other.txt").write_text("second")
            return Result(worker.name, True, "done")
        return original(cfg, worker, prompt, path, readonly=readonly)

    monkeypatch.setattr(engine, "run_worker", run)
    return replies, prompts


def board(editors=None, **options):
    return studio.create("demo", "Goal", "Keep the first line", ["app.txt", "other.txt"],
                         editors or ["edit", "reviser"], "judge", **options)


def perform(role):
    j = queue.claim()
    assert j and j["plan"].reason == role
    return queue.perform(j)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def test_parallel_integration_retests_latest_head(setup, repo):
    bid = board()
    one = studio.add(bid, "First file", ["app.txt"])
    two = studio.add(bid, "Second file", ["other.txt"])
    three = studio.add(bid, "Third pass", ["app.txt"], after=[one, two])
    assert queue.claim() is None
    studio.start(bid)
    with ThreadPoolExecutor(4) as pool:
        claims = list(filter(None, pool.map(lambda _: queue.claim(), range(4))))
    assert len(claims) == len({j["id"] for j in claims}) == 2
    claims.sort(key=lambda j: j["task"])
    assert [queue.perform(c).status for c in claims] == ["candidate", "candidate"]
    first = perform("review")
    assert first.status == "integrated", first.summary
    before = studio.report(bid)
    assert before["items"][2]["state"] == "waiting"
    assert before["jobs"][-1]["base"] == before["head"] != before["base"]
    second = perform("review")
    assert second.status == "integrated", second.summary
    assert ledger.get_run(second.run_id)["checks"][0]["passed"]
    assert perform("edit").status == "candidate"
    assert perform("review").status == "integrated"
    b = studio.report(bid)
    assert queue.claim() is None and b["state"] == "idle"
    assert b["items"][-1]["id"] == three
    assert sum(j["verified"] for j in b["jobs"]) == 3
    assert cluster.status()["last_hour"]["verified"] == briefing.report()["studios"][0]["integrated"] == 3
    assert b["tokens"] is None
    assert git(repo, "show", b["head"] + ":other.txt") == "second"
    assert git(repo, "show", b["head"] + ":app.txt").count("edited") == 2
    assert git(repo, "rev-parse", "HEAD") == b["base"]
    assert not git(repo, "status", "--porcelain")
    assert git(repo, "worktree", "list").count("[") == 1
    with pytest.raises(RuntimeError):
        engine.accept(config.load(), second.run_id, force=True)
    with pytest.raises(RuntimeError):
        engine.discard(config.load(), first.run_id)


def test_discovery_memory_cli_and_mcp(setup, capsys):
    replies, prompts = setup
    capsys.readouterr()
    main(["studio", "create", "demo", "Write a line", "--criteria", "Works", "--editor", "edit",
          "--file", "app.txt", "--reviewer", "judge", "--scout", "scout", "--budget", "1"])
    bid = capsys.readouterr().out.strip()
    assert dashboard.state()["studios"][0]["id"] == mcp_server.list_studios()[0]["id"] == bid
    assert mcp_server.studio_note(bid, "suggestion", "Preserve first line", target="edit")["advisory"]
    assert not mcp_server.studio_board(bid)["jobs"]
    replies.extend(['{"step":"Append","files":["app.txt"]}', "LGTM"])
    main(["studio", "start", bid])
    assert perform("scout").status == "discovered"
    assert perform("edit").status == "candidate"
    assert perform("review").status == "integrated"
    assert "Preserve first line" not in prompts[0][1] + prompts[2][1]
    assert "Preserve first line" in prompts[1][1]
    b = studio.report(bid)
    assert b["tokens"] == 22 and b["unmetered"] == 1
    assert len([e for e in b["events"] if e["kind"] == "retired"]) == 3
    assert queue.claim() is None
    with pytest.raises(ValueError):
        mcp_server.studio_note(bid, "integrated", "fake")


@pytest.mark.parametrize("reply", ['{"step":"Escape","files":[".env"]}', '{"step":null}',
                                  '{"step":"a","step":"b","files":["app.txt"]}', 'nonsense'])
def test_no_unbounded_discovery(setup, reply):
    setup[0].append(reply)
    bid = board(scout="scout")
    studio.start(bid)
    assert perform("scout").status == ("finished" if reply == '{"step":null}' else "held")
    assert not studio.report(bid)["items"] and queue.claim() is None


def test_conflicts_duplicates_and_contest(setup):
    bid = board()
    one = studio.add(bid, "Tune timing", ["app.txt"], contest="time")
    with pytest.raises(ValueError, match="duplicate"):
        studio.add(bid, "TUNE   Timing", ["app.txt"])
    with pytest.raises(ValueError, match="prerequisite"):
        studio.add(bid, "Next", ["app.txt"], after=["unknown"])
    studio.add(bid, "Tune timing", ["app.txt"], contest="time")
    studio.add(bid, "After", ["app.txt"], after=[one])
    studio.start(bid)
    a, b = queue.claim(), queue.claim()
    assert a and b and not queue.claim()
    queue.perform(b)
    assert perform("review").status == "integrated"
    assert queue.perform(a).status == "superseded"
    assert [i["state"] for i in studio.report(bid)["items"]] == ["superseded", "integrated", "editing"]


def test_rejected_review_blocks_overlap_dependency(setup):
    setup[0].append("LGTM but revise")
    bid = board()
    first = studio.add(bid, "First", ["app.txt"])
    studio.add(bid, "Wait", ["app.txt"], after=[first])
    studio.start(bid)
    perform("edit")
    assert perform("review").status == "held"
    b = studio.report(bid)
    assert b["base"] == b["head"] and b["width"] == 1 and queue.claim() is None
    studio.retry(bid, first)
    studio.start(bid)
    assert queue.claim()["plan"].workers == ["reviser"]


def test_fresh_worker_after_limit(setup):
    bid = board(["limit", "edit"])
    studio.add(bid, "First", ["app.txt"])
    studio.start(bid)
    assert perform("edit").status == "replacement"
    assert perform("edit").status == "candidate"
    assert perform("review").status == "integrated"
    b = studio.report(bid)
    assert b["width"] == 2 and b["attempts"] == 2


def test_test_failure_skips_reviewer(setup):
    bid = board(["reviser"])
    studio.add(bid, "Second file", ["other.txt"])
    studio.start(bid)
    perform("edit")
    review = perform("review")
    assert review.status == "held" and not ledger.get_run(review.run_id)["checks"][0]["passed"]
    assert [name for name, _ in setup[1]] == ["reviser"]


def test_scope_rejected_before_testing(setup):
    with pytest.raises(ValueError):
        board(["judge"])
    with pytest.raises(ValueError):
        board(["edit"], scout="reviser")
    bid = board(["secret"])
    with pytest.raises(ValueError):
        studio.add(bid, "Bad", ["outside.txt"])
    studio.add(bid, "First", ["app.txt"])
    studio.start(bid)
    outcome = perform("edit")
    assert outcome.status == "held" and "unapproved" in outcome.summary
    assert not queue.claim()


def test_pause_budget_and_ordinary_checkout_lock(setup):
    bid = board(budget=1)
    studio.add(bid, "First", ["app.txt"])
    studio.add(bid, "Too many", ["app.txt"])
    studio.start(bid)
    a = queue.claim()
    cfg = config.load()
    rid = queue.submit(cfg, Plan("code", "single", ["reviser"], "standard", "rules"), cfg.projects["demo"], "Fix")
    assert not queue.claim(rid) and queue.get(rid)["waiting_for"] == "Checkout busy"
    queue.cancel(rid)
    studio.pause(bid)
    queue.perform(a)
    assert not queue.claim()
    studio.start(bid)
    assert perform("review").status == "integrated"
    assert studio.report(bid)["reason"] == "Edit budget exhausted"
    assert not queue.claim()


def test_stale_assignment_not_replayed(setup):
    bid = board()
    studio.add(bid, "First", ["app.txt"])
    studio.start(bid)
    a = queue.claim()
    with ledger.db(write=True) as con:
        con.execute("update jobs set heartbeat=1 where id=?", (a["id"],))
    assert queue.claim() is None
    assert studio.report(bid)["jobs"][0]["state"] == "uncertain"
    queue.retire(a["id"])
    assert studio.report(bid)["state"] == "paused" and queue.claim() is None


def test_deadline_cancels_queued_and_blocks_late_review(setup):
    bid = board()
    studio.add(bid, "First", ["app.txt"])
    studio.add(bid, "Second file", ["other.txt"])
    studio.start(bid)
    perform("edit")
    with ledger.db(write=True) as con:
        con.execute("update studios set deadline=?", (time.time() - 1,))
    assert not queue.claim()
    b = studio.report(bid)
    assert b["state"] == "expired" and b["head"] == b["base"]
    assert b["jobs"][-1]["state"] == "cancelled"
    with pytest.raises(ValueError):
        studio.start(bid)


def test_base_drift_pauses_work(setup, repo):
    bid = board()
    studio.add(bid, "First", ["app.txt"])
    studio.start(bid)
    git(repo, "commit", "--allow-empty", "-m", "later")
    outcome = perform("edit")
    assert outcome.status == "failed" and "base changed" in outcome.summary
    assert studio.report(bid)["state"] == "paused" and not setup[1]


def test_only_selected_published_memory_reaches_workers(setup):
    pending = team.remember("demo", "Unconfirmed guess", "worker", proposal=True)
    with pytest.raises(ValueError, match="published"):
        board(memory=[pending])
    approved = team.remember("demo", "Keep file format", "guide", "private technical detail")
    bid = board(memory=[approved])
    studio.add(bid, "Append", ["app.txt"])
    studio.start(bid)
    perform("edit")
    prompt = setup[1][0][1]
    assert "Keep file format" in prompt and "private technical detail" not in prompt
    assert "Unconfirmed guess" not in prompt


def test_pool_capacity_affects_editor_choice(setup, fo_home):
    import yaml
    f = fo_home / "config.yaml"
    raw = yaml.safe_load(f.read_text())
    raw["workers"]["edit"]["pool"] = "unconfigured"
    f.write_text(yaml.safe_dump(raw))
    bid = board()
    studio.add(bid, "First", ["app.txt"])
    studio.start(bid)
    assert queue.claim()["plan"].workers == ["reviser"]


def test_worktree_registry_is_locked_across_linked_checkouts(fo_home, repo):
    from fusionopen import worktree
    project = config.Project("source", repo)
    path, branch = worktree.create(project, "sample", "editor")
    linked = config.Project("linked", path)
    waiting, entered = threading.Event(), threading.Event()

    def open_linked():
        waiting.set()
        with worktree._metadata_lock(linked):
            entered.set()

    try:
        with ThreadPoolExecutor(1) as pool:
            with worktree._metadata_lock(project):
                attempt = pool.submit(open_linked)
                assert waiting.wait(5)
                assert not entered.wait(.4)
            attempt.result(timeout=10)
            assert entered.is_set()
        assert len(list((fo_home / "worktree-locks").glob("*.sqlite"))) == 1
    finally:
        worktree.remove(project, path, branch, delete_branch=True)


def test_incompatible_parallel_changes_preserve_previous_tip(setup, repo):
    projects = config.load().projects
    # Both individual changes are valid on the original tree. Their combination is invalid.
    projects["demo"].test = (f'"{sys.executable}" -c "from pathlib import Path; '
                             "assert not (Path('other.txt').exists() and 'edited' in Path('app.txt').read_text())\"")
    config.save_projects(projects)
    bid = board()
    studio.add(bid, "First file", ["app.txt"])
    studio.add(bid, "Second file", ["other.txt"])
    studio.start(bid)
    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(queue.perform, [queue.claim(), queue.claim()]))
    assert [o.status for o in outcomes] == ["candidate", "candidate"]
    assert perform("review").status == "integrated"
    tip = studio.report(bid)["head"]
    last = perform("review")
    assert last.status == "held" and "tests failed" in last.summary
    assert studio.report(bid)["head"] == tip
    assert git(repo, "rev-list", "--count", "HEAD.." + tip) == "1"
    assert sum(n == "judge" for n, _ in setup[1]) == 1


def test_queued_grant_revocation_and_global_pause(setup, fo_home):
    bid = board()
    studio.add(bid, "First", ["app.txt"])
    studio.add(bid, "Another", ["app.txt"])
    studio.start(bid)
    assert len(studio.report(bid)["jobs"]) == 1
    queue.pause(True)
    assert not queue.claim()
    queue.pause(False)
    projects = config.load().projects
    projects["demo"].workers = ["edit", "reviser"]
    config.save_projects(projects)
    outcome = perform("edit")
    assert outcome.status == "failed" and studio.report(bid)["state"] == "paused"
    assert not setup[1] and not queue.claim()

def test_item_decision_survives_refresh_and_releases_only_its_item(setup):
    from fusionopen import desk
    bid = board()
    item = studio.add(bid, "Pick style", ["app.txt"])
    other = studio.add(bid, "Independent", ["other.txt"])
    q = desk.ask("demo", bid, item, "Sky?", ["Amber", "Blue"])["id"]
    with pytest.raises(ValueError):
        desk.ask("demo", bid, item, "Again?", ["x", "y"])
    studio.start(bid)
    assert [j["item"] for j in studio.report(bid)["jobs"]] == [other]
    assert desk.activity("demo")["pending"][0]["id"] == q
    for project, choice in [("foreign", "Blue"), ("demo", "invalid")]:
        with pytest.raises(ValueError):
            desk.answer(project, q, choice)
    assert desk.answer("demo", q, "Blue")["changed"]
    assert not desk.answer("demo", q, "Blue")["changed"]
    with pytest.raises(ValueError):
        desk.answer("demo", q, "Amber")
    report = studio.report(bid)
    assert [j["item"] for j in report["jobs"]] == [other, item]
    from fusionopen import studio_work
    assert studio_work._context(report, "edit", report["items"][0])["decision"]["answer"] == "Blue"
    assert not studio_work._context(report, "edit", report["items"][1])["decision"]


def test_decision_does_not_restart_a_paused_board(setup):
    from fusionopen import desk
    bid = board()
    item = studio.add(bid, "Choose first", ["app.txt"])
    q = desk.ask("demo", bid, item, "Select", ["a", "b"])["id"]
    studio.start(bid)
    assert studio.report(bid)["state"] == "running" and queue.claim() is None
    studio.pause(bid)
    desk.answer("demo", q, "a")
    assert not studio.report(bid)["jobs"]
    studio.start(bid)
    assert queue.claim()
