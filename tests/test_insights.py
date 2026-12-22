from dataclasses import replace
import json
import time

import pytest

from fusionopen import cluster, config, coordinator, engine, insights, ledger, swarm
from fusionopen.adapters.base import Result
from fusionopen.cli import main
from .conftest import write_config


@pytest.fixture
def routes(fo_home, tmp_path, fake_agents):
    config.save_projects({"A": config.Project("A", tmp_path, workers=["advisor", "editor"]),
                          "B": config.Project("B", tmp_path, isolation="none")})
    write_config(fo_home, {"advisor": dict(type="api", provider="local", model="first", pool="gpu", units=2),
                           "editor": dict(type="cli", command=fake_agents["edit"] + ["{prompt}"]),
                           "restricted": dict(type="api", provider="local", model="hidden")},
                 extra={"providers": {"local": {"kind": "loopback", "base_url": "http://127.0.0.1:1"}}})
    return config.load()


def run(project="A", winner="advisor", state="answered"):
    rid = ledger.new_run(project, "secret", "standard", "single", "rules")
    ledger.update_run(rid, finished=time.time(), status=state, winner=winner)
    return rid


def test_recording_reports_with_historical_model(routes, monkeypatch):
    data = {"prompt_tokens": 300, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 60}}
    monkeypatch.setattr(engine, "run_worker", lambda *a, **k: Result("advisor", True, "private",
                                                                     meta={"usage": data}))
    rid = run(state="merged")
    engine._run(routes, rid, "advisor", "private", None, "answer", readonly=True)
    with ledger.db(write=True) as db:
        swarm.meter(db, rid, 1, data)
    routes.workers["advisor"].model = "second"
    engine._run(routes, run(), "advisor", "private", None, "answer", readonly=True)
    engine._run(routes, run("B"), "advisor", "private", None, "answer", readonly=True)
    report = insights.report("A")
    assert report["totals"]["total_tokens"] == 800
    assert report["totals"]["cached_tokens"] == 120
    assert report["totals"]["cache_percent"] == 20
    assert report["totals"]["merged"] == 1
    assert report["totals"]["tokens_per_merge"] == 800
    assert {r["model"] for r in report["routes"]} == {"first", "second"}
    assert "private" not in json.dumps(report) and "secret" not in json.dumps(report)


def test_legacy_meter_is_used_at_most_once(routes):
    rid = run()
    ledger.add_attempt(rid, "advisor", "brief", True, False, None, "private", time.time()-1)
    with ledger.db() as db:
        swarm.meter(db, rid, 1.2, dict(input_tokens=101, output_tokens=60))
    row = insights.report("A")["routes"][0]
    assert row["total_tokens"] == 161 and row["model"] is None
    ledger.add_attempt(rid, "advisor", "brief", False, True, None, "private", time.time()-1)
    row = insights.report("A")["routes"][0]
    assert row["total_tokens"] is None and row["reports"] == 0
    assert row["calls"] == 2 and row["limited"] == 1 and row["first_calls"] == 1


def test_counts_unknowns_and_rates(routes):
    route = routes.workers["advisor"]
    rid = run(state="merged")
    ledger.add_attempt(rid, "advisor", "answer", False, False, None, "", time.time()-2,
                       route=route, usage={"total_tokens": False})
    ledger.add_attempt(rid, "advisor", "answer", True, False, None, "", time.time()-1,
                       route=route, usage={"input_tokens": 25, "output_tokens": 100,
                                           "input_tokens_details": {"cached_tokens": 90}})
    with ledger.db() as db:
        db.execute("update attempts set started=finished-2")
    r = insights.report("A")["totals"]
    assert r["calls"] == 2 and r["successes"] == 1 and r["first_call_successes"] == 0
    assert r["p95_ms"] == 2000 and r["output_per_second"] == 50
    assert r["merged"] == 1 and r["reports"] == 1 and r["tokens_per_merge"] is None
    assert r["cache_percent"] is None and r["cached_tokens"] is None
    assert insights.report("B")["totals"]["output_per_second"] is None
    assert ledger.token_counts(None) == (None, None, None, None)
    assert ledger.token_counts(dict(input_tokens=True, output_tokens=10**14, total_tokens=-1)) == (None,)*4


@pytest.mark.parametrize("hours", [True, -1, 0, 721, 2.5])
def test_report_window(routes, hours):
    with pytest.raises(ValueError):
        insights.report("A", hours)


def test_specialist_stays_in_declared_lane_and_pool(routes):
    cluster.configure("gpu", 6, 4, 4)
    s = insights.create("A", "Analyst", "advisor", "ask", "Only report observed measurements.")["id"]
    assert insights.listing("A")[0]["available"] and not insights.listing("B")
    assert "scope" not in insights.listing("A")[0]
    args = ("A", s, "Edit the game files", "unique")
    rid = insights.queue(*args, lane="batch")["id"]
    assert insights.queue(*args, lane="batch")["id"] == rid
    j = coordinator.get(rid)
    assert j["lane"] == "batch" and j["plan"]["kind"] == "ask"
    assert j["plan"]["workers"] == ["advisor"] and j["task"].startswith("Only report observed")
    with ledger.db() as db:
        assert cluster.requests(db)[rid] == {"gpu": 2}
    with pytest.raises(ValueError):
        insights.queue(*args, lane="interactive")
    with pytest.raises(ValueError):
        insights.queue("B", s, "question", "a")
    insights.remove("A", s)
    with pytest.raises(ValueError):
        insights.queue("A", s, "another", "b")
    assert coordinator.get(rid)["state"] == "queued"


@pytest.mark.parametrize("project,worker,kind", [
    ("A", "advisor", "code"), ("B", "editor", "code"), ("A", "editor", "ask"),
    ("C", "advisor", "ask"), ("A", "restricted", "ask"), ("A", "advisor", "admin")])
def test_specialist_boundaries(routes, project, worker, kind):
    with pytest.raises(ValueError):
        insights.create(project, "role", worker, kind, "instructions")


def test_recheck_before_submission(routes, monkeypatch):
    s = insights.create("A", "Editor", "editor", "code", "Stay in project.")["id"]
    with pytest.raises(ValueError):
        insights.create("A", "EDITOR", "editor", "code", "Duplicate")
    routes.workers["editor"] = replace(routes.workers["editor"], command=["changed-command"])
    monkeypatch.setattr(config, "load", lambda: routes)
    assert not insights.listing("A")[0]["available"]
    with pytest.raises(ValueError):
        insights.queue("A", s, "Ask a question", "q")
    assert not coordinator.snapshot()["jobs"]


def test_cli_profile_lifecycle(routes, capsys):
    main(["specialist", "add", "A", "Reviewer", "advisor", "ask", "Explain"])
    sid = json.loads(capsys.readouterr().out)["id"]
    main(["specialist", "list", "A"])
    assert json.loads(capsys.readouterr().out)[0]["id"] == sid
    main(["specialist", "queue", "A", sid, "Question", "--key", "one"])
    assert coordinator.get(json.loads(capsys.readouterr().out)["id"])["state"] == "queued"
    main(["insights", "A", "--hours", "1"])
    assert json.loads(capsys.readouterr().out)["totals"]["calls"] == 0
    main(["specialist", "remove", "A", sid])
    assert json.loads(capsys.readouterr().out)["removed"]

def test_specialist_conversation_releases_slot_and_carries_history(routes, monkeypatch):
    from fusionopen import desk
    cluster.configure("gpu", 6, 4, 4)
    sid = insights.create("A", "Analyst", "advisor", "ask", "Explain")["id"]
    monkeypatch.setattr(engine, "run_worker", lambda *a, **kw: Result("advisor", True, "First reply"))
    job = desk.talk("A", sid, "First", "m1")
    assert desk.talk("A", sid, "First", "m1") == job
    with pytest.raises(ValueError):
        desk.talk("A", sid, "Second", "m2")
    with pytest.raises(ValueError):
        desk.session("A", sid, "sleep")
    coordinator.perform(coordinator.claim())
    assert desk.activity("A")["sessions"][0]["turns"][0]["reply"] == "First reply"
    assert desk.session("A", sid, "sleep")["paused"]
    with pytest.raises(ValueError):
        desk.talk("A", sid, "new", "m2")
    desk.session("A", sid, "wake")
    rid = desk.talk("A", sid, "new", "m2")["id"]
    assert "First reply" in coordinator.get(rid)["task"]
    coordinator.perform(coordinator.claim())
    assert not desk.session("A", sid, "reset")["turns"]
    with pytest.raises(ValueError):
        desk.talk("B", sid, "foreign", "m3")

def test_phone_thread_is_pinned_and_private(routes, monkeypatch):
    from fusionopen import companion, mobile, desk
    cluster.configure("gpu", 6, 4, 4)
    profile = insights.create("A", "Analyst", "advisor", "ask", "Explain")["id"]
    edit = insights.create("A", "Editor", "editor", "code", "Change")["id"]
    def phone(name):
        g = companion.issue("A", "phone", "browser", ["chat"], profile=name)
        return companion.login(g["key"])[0]
    with pytest.raises(ValueError):
        phone(edit)
    sid = phone(profile)
    monkeypatch.setattr(engine, "run_worker", lambda *a, **kw: Result("advisor", True, "Private reply"))
    data = dict(op="ask", prompt="Clarify", nonce="q1")
    with pytest.raises(ValueError):
        mobile.act(sid, data | {"profile": edit})
    assert mobile.act(sid, data) == mobile.act(sid, data)
    coordinator.perform(coordinator.claim())
    assert companion.read(sid)["studio"]["chat"]["turns"][0]["reply"] == "Private reply"
    assert not desk.activity("A")["sessions"][0]["turns"]
    assert not companion.read(phone(profile))["studio"]["chat"]["turns"]
    insights.remove("A", profile)
    assert companion.read(sid)["studio"]["chat"] is None
