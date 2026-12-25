"""A private ledger and fake workers only. No live providers or GPUs."""
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from fusionopen import cli, config, coordinator, dashboard, engine, execution, ledger, traces
from fusionopen.adapters import Result
from fusionopen.orchestrator import Plan
from .conftest import write_config


@pytest.fixture
def lab(fo_home, repo, fake_agents):
    config.save_projects({"demo": config.Project("demo", repo, test=f'"{sys.executable}" -c "pass"'),
                          "other": config.Project("other", repo)})
    write_config(fo_home, {w: {"type": "cli", "command": fake_agents[w] + ["{prompt}"]}
                           for w in ("edit", "noop", "lgtm", "secret", "limit", "reviser")})
    return config.load()


def plan(*workers, pattern="single"):
    return Plan("code", pattern, list(workers or ("edit",)), "standard", "rules")


def record(cfg, monkeypatch, *, label=True, usage=True, task="private request", model="first"):
    p = cfg.projects["demo"]
    rid = ledger.new_run(p.name, task, "standard", "single", "rules")
    execution.begin(rid, p, plan())
    cfg.workers["edit"].model = model
    info = {"usage": {"prompt_tokens": 10, "completion_tokens": 5}} if usage else {}
    info.update(tool_calls=[{"title": "private tool"}], permissions=[{"title": "private file", "allowed": False}])
    monkeypatch.setattr(engine, "run_worker", lambda *a, **kw: Result("edit", True, "private output", meta=info))
    res = engine._run(cfg, rid, "edit", "private prompt", None, "draft")
    execution.check(rid, "candidate", label, call=res.trace_id)
    ledger.update_run(rid, status="ready" if label else "failed", finished=time.time(), summary="private note")
    return rid


def test_replay_redaction_prefix_and_limits(lab, monkeypatch):
    rid = record(lab, monkeypatch)
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected execution")
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(engine, "run_worker", forbidden)
    monkeypatch.setattr(engine, "_judge_tests", forbidden)
    monkeypatch.setattr(coordinator, "submit", forbidden)
    before = ledger.get_run(rid)
    a = traces.replay("demo", rid)
    assert a == traces.replay("demo", rid)
    assert a["dispatch"] is False and a["summary"]["total_tokens"] == 15
    assert a["calls"][0]["denied"] == 1 and a["calls"][0]["tools"] == 1
    assert a["summary"]["state"] == "ready"
    prefix = traces.replay("demo", rid, step=2, require_check=True)
    assert len(prefix["timeline"]) == 2 and prefix["summary"]["state"] == "running"
    assert "ok" not in prefix["calls"][0] and "test_passed" not in prefix["calls"][0]
    assert prefix["simulation"]["holds"] == ["no_passing_check"]
    assert traces.replay("demo", rid, max_tokens=14)["simulation"]["holds"] == ["token_budget"]
    assert traces.replay("demo", rid, max_tokens=15, require_check=True)["simulation"]["within_limits"]
    assert traces.replay("demo", rid, max_tokens=0)["digest"] == a["digest"]
    assert ledger.get_run(rid) == before
    with ledger.db() as db:
        events = [tuple(e) for e in db.execute("select * from trace_events")]
    for data in (a, events, traces.report("demo"), traces.dataset("demo")):
        assert "private" not in json.dumps(data) and str(lab.projects["demo"].path) not in json.dumps(data)


def test_comparison_requires_matching_contract_and_dataset_groups(lab, monkeypatch, capsys):
    first = record(lab, monkeypatch)
    second = record(lab, monkeypatch, label=False, model="second")
    different = record(lab, monkeypatch, task="other request")
    lab.projects["demo"].test = "other test"
    other_check = record(lab, monkeypatch)
    replay = traces.replay("demo", second, baseline=first)
    assert replay["comparison"]["regression"] and replay["comparison"]["delta_tokens"] == 0
    for a, b in [(second, first), (first, different), (first, other_check), (first, first)]:
        with pytest.raises(ValueError, match="compare completed"):
            traces.replay("demo", b, baseline=a)
    report = traces.report("demo")
    assert report["regressions"] == 1 and report["failures"] == {"verification": 1}
    assert {c["model"] for c in report["scorecards"]} == {"first", "second"}
    rows = traces.dataset("demo")
    assert rows["passed"] == 3 and rows["failed"] == 1 and rows["groups"] == 3
    assert not rows["training"] and not rows["one_class"]
    examples = rows["examples"]
    assert examples[0]["split"] == examples[1]["split"] == "train" and examples[-1]["split"] == "holdout"
    assert all(s not in json.dumps(examples) for s in ("edit", "first", "private", first, "demo", "second"))
    cli.main(["trace", "dataset", "demo", "--jsonl"])
    assert [json.loads(s) for s in capsys.readouterr().out.splitlines()] == examples


def test_no_implicit_legacy_or_cross_checkout_credit(lab, tmp_path, monkeypatch):
    rid = record(lab, monkeypatch)
    assert traces.report("other")["runs"] == []
    with pytest.raises(ValueError):
        traces.replay("other", rid)
    p = lab.projects["demo"]
    p.path = tmp_path / "replacement"
    config.save_projects(lab.projects)
    assert not traces.report("demo")["runs"]
    with pytest.raises(ValueError):
        traces.replay("demo", rid)


def test_reconstructed_history_cannot_label_or_win(lab):
    job = coordinator.submit(lab, plan(), lab.projects["demo"], "private job")
    assert coordinator.claim(job)
    ledger.add_attempt(job, "edit", "draft", True, False, None, "private reply", time.time()-1)
    ledger.update_run(job, status="merged", finished=time.time(), winner="edit")
    with ledger.db(write=True) as db:
        db.execute("insert into checks(run_id,worker,revision,passed,detail,created) values(?,?,?,?,?,?)",
                   (job, "edit", "old", 1, "private detail", time.time()))
    a = traces.replay("demo", job, require_check=True)
    assert a["summary"]["coverage"] == "historical" and a["summary"]["last_check"] is None
    assert a["simulation"]["holds"] == ["no_passing_check"]
    assert not traces.dataset("demo")["examples"]
    assert "private" not in json.dumps(a)


def test_real_task_and_owner_transition(lab, repo):
    rid = coordinator.run_now(lab, plan(), lab.projects["demo"], "private task").run_id
    a = traces.replay("demo", rid)
    assert a["summary"]["state"] == "ready" and a["summary"]["last_check"] is True
    assert a["summary"]["queue_ms"] is not None
    assert traces.replay("demo", rid, max_ms=0)["simulation"]["holds"] == ["time_budget"]
    engine.accept(lab, rid)
    b = traces.replay("demo", rid)
    assert b["summary"]["state"] == "merged"
    assert b["summary"]["elapsed_ms"] == a["summary"]["elapsed_ms"]
    assert a["timeline"] == b["timeline"][:-1]
    assert a["digest"] == traces.replay("demo", rid, step=len(a["timeline"]))["digest"]
    assert traces.dataset("demo")["passed"] == 1


def test_no_tests_and_successful_output_never_create_labels(lab):
    lab.projects["demo"].test = None
    rid = engine.execute(lab, plan(), lab.projects["demo"], "work").run_id
    result = traces.replay("demo", rid, max_tokens=100, require_check=True)
    assert result["simulation"]["holds"] == ["missing_usage", "no_passing_check"]
    assert result["summary"]["total_tokens"] is None
    assert not traces.dataset("demo")["examples"]


def test_fanout_out_of_order_completions_and_duplicate_prompts(lab):
    rid = engine.execute(lab, plan("edit", "noop", pattern="fanout"), lab.projects["demo"], "work").run_id
    result = traces.replay("demo", rid)
    assert result["summary"]["selected"] == "edit" and result["summary"]["last_check"] is True
    assert result["summary"]["repeated_bytes"] > 0
    assert result["summary"]["failures"] == {"no_change": 1}
    assert {c["worker"]: c.get("test_passed") for c in result["calls"]} == {"edit": True, "noop": None}
    assert traces.dataset("demo")["passed"] == 1


def test_rate_limit_and_policy_outcomes_are_distinct(lab):
    for worker, category in [("limit", "rate_limit"), ("secret", "policy")]:
        out = engine.execute(lab, plan(worker), lab.projects["demo"], "work")
        assert category in traces.replay("demo", out.run_id)["summary"]["failures"]
    assert out.status == "blocked"
    assert traces.report("demo")["runs"][0]["last_check"] is True
    assert not traces.dataset("demo")["examples"]


def test_partial_usage_cannot_meet_a_budget(lab, monkeypatch):
    rid = ledger.new_run("demo", "task", "standard", "single", "rules")
    execution.begin(rid, lab.projects["demo"], plan())
    for usage in ({"input_tokens": 12, "output_tokens": 3, "input_tokens_details": {"cached_tokens": 5}}, {}):
        monkeypatch.setattr(engine, "run_worker", lambda *a, **kw: Result("edit", True, "ok", meta={"usage": usage}))
        engine._run(lab, rid, "edit", "same", None, "draft")
    replay = traces.replay("demo", rid, max_tokens=100)
    assert replay["simulation"]["holds"] == ["missing_usage"]
    assert replay["summary"]["measured_tokens"] == 15 and replay["summary"]["total_tokens"] is None
    card = traces.report("demo")["scorecards"][0]
    assert card["tokens_reported"] == 1 and card["measured_cached_tokens"] == 5
    assert card["repeated_bytes"] == 4


def test_in_place_check_is_visible_but_cannot_label(lab, monkeypatch):
    lab.projects["demo"].isolation = "none"
    rid = record(lab, monkeypatch)
    assert traces.replay("demo", rid)["summary"]["last_check"] is True
    assert not traces.dataset("demo")["examples"]
    assert traces.report("demo")["scorecards"][0]["checked"] == 0


def test_reviewer_not_credited_with_editor_test(lab):
    out = engine.execute(lab, plan("edit", "lgtm", pattern="critique"), lab.projects["demo"], "work")
    report = traces.report("demo")
    assert {c["worker"]: c["checked"] for c in report["scorecards"]} == {"edit": 1, "lgtm": 0}
    assert traces.replay("demo", out.run_id)["summary"]["completed"] == 2


def test_exception_survives_without_exposing_detail(lab, monkeypatch):
    def crash(*args, **kw):
        raise TimeoutError("private error")
    monkeypatch.setattr(engine, "run_worker", crash)
    with pytest.raises(TimeoutError):
        engine.execute(lab, Plan("ask", "single", ["edit"], "standard", "rules"), lab.projects["demo"], "task")
    report = traces.report("demo")
    assert report["failures"] == {"timeout": 1}
    assert "private" not in json.dumps(report) and report["runs"][0]["state"] == "failed"


@pytest.mark.parametrize("options", [{"step": 0}, {"step": 1000}, {"max_ms": True}, {"max_tokens": -1},
                                     {"require_check": "true"}])
def test_invalid_options(lab, monkeypatch, options):
    with pytest.raises(ValueError):
        traces.replay("demo", record(lab, monkeypatch), **options)


def test_owner_dashboard_and_mcp(lab, monkeypatch):
    from fusionopen import mcp_server
    rid = record(lab, monkeypatch, usage=False)
    assert mcp_server.trace_report("demo")["scorecards"][0]["tokens_reported"] == 0
    assert not mcp_server.trace_replay("demo", rid)["dispatch"]
    with dashboard.make_server(0) as srv:
        url = f"http://127.0.0.1:{srv.server_port}"
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            def post(action, token=dashboard.TOKEN, **kwargs):
                req = urllib.request.Request(url+"/api/trace/"+action,
                                             data=json.dumps({"project": "demo", **kwargs}).encode(),
                                             headers={"x-fusionopen-token": token})
                with urllib.request.urlopen(req, timeout=10) as response:
                    return json.load(response)
            with pytest.raises(urllib.error.HTTPError) as exc:
                post("report", "wrong")
            assert exc.value.code == 403
            assert post("report") == traces.report("demo")
            assert post("replay", run=rid) == traces.replay("demo", rid)
            assert post("dataset") == traces.dataset("demo")
        finally:
            srv.shutdown()
            thread.join(5)
