import json
import time
from types import SimpleNamespace

import pytest

from fusionopen import (cluster, companion, config, engine, forecast, inference, inference_replay,
                        ledger, loopback, mcp_server, telemetry)
from fusionopen.adapters.base import Result
from fusionopen.cli import main
from .conftest import write_config


@pytest.fixture
def lab(fo_home, tmp_path, monkeypatch):
    config.save_projects({p: config.Project(p, tmp_path / p, workers=["lab", "api", "editor"], isolation="none")
                          for p in ("demo", "other")})
    write_config(fo_home, {
        "lab": dict(type="api", provider="gpu", model="v1", pool="machines", units=2, timeout=60),
        "api": dict(type="api", provider="remote", model="v1"),
        "secret": dict(type="api", provider="gpu", model="hidden", pool="machines"),
        "editor": dict(type="cli", command=["test", "{prompt}"], pool="machines")},
        extra={"providers": {"gpu": dict(kind="loopback", base_url="http://127.0.0.1:8081/v1"),
                             "remote": dict(base_url="https://example.invalid/v1", api_key_env="PRIVATE_ENV")}})
    cluster.configure("machines", 16, 12, 12, interactive=2, reserved=1)
    monkeypatch.setattr(loopback, "fetch", lambda *a, **kw: pytest.fail("unexpected model probe"))
    return config.load()


def record(cfg, name="lab", n=6, seconds=4, project="demo", ok=True):
    for _ in range(n):
        rid = ledger.new_run(project, "do not share", "standard", "single", "rules")
        ledger.add_attempt(rid, name, "answer", ok, False, None, "private response", time.time()-seconds,
                           route=cfg.workers[name], cfg=cfg, usage={"input_tokens": 1024, "output_tokens": 256})
        ledger.update_run(rid, finished=time.time(), status="answered" if ok else "failed", winner=name)


def test_simultaneous_runs_retry_a_duplicate_id_without_overwriting(lab, monkeypatch):
    ids = iter(["abcd00000001", "abcd00000001", "abcd00000002"])
    monkeypatch.setattr(ledger, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=next(ids))))
    monkeypatch.setattr(ledger, "time", SimpleNamespace(strftime=lambda fmt: "20000101-120000-", time=lambda: 1))
    first, second = [ledger.new_run("demo", label, "standard", "single", "rules") for label in ("a", "b")]
    assert first.endswith("abcd00000001") and second.endswith("abcd00000002")
    with ledger.db() as db:
        assert dict(db.execute("select id,task from runs")) == {first: "a", second: "b"}


def test_planning_is_read_only_and_cold_start_is_honest(lab):
    original = cluster.status()
    plan = mcp_server.inference_plan("demo", requests=128)
    assert plan["worker"] == "lab" and plan["advisory"] and plan["wave"] == 1
    assert plan["action"] == "pilot" and plan["estimate_s"] is None
    assert plan["estimated_api_usd"] == 0 and plan["avoided_api_usd"] is None
    assert [r["worker"] for r in plan["routes"]] == ["lab"]
    assert inference.plan("demo", model="hidden")["routes"] == []
    assert cluster.status() == original
    with ledger.db() as db:
        for table in ("jobs", "allocations", "runs", "attempts", "inference_settings"):
            assert db.execute("select count(*) from " + table).fetchone()[0] == 0


def test_timing_is_bound_to_project_worker_model_and_size(lab, monkeypatch):
    record(lab, n=4)
    record(lab, n=10, project="other")
    assert inference.plan("demo")["estimate_s"] is None
    monkeypatch.setattr(engine, "run_worker", lambda *a, **kw: Result(
        "lab", True, "private", meta={"usage": {"prompt_tokens": 1024, "completion_tokens": 256}}))
    rid = ledger.new_run("demo", "example", "standard", "single", "rules")
    engine._run(lab, rid, "lab", "example", None, "answer")
    record(lab, n=1)
    result = inference.plan("demo", requests=12)
    assert result["action"] == "split" and result["wave"] == 5
    assert 12 <= result["estimate_s"] < 14
    assert result["routes"][0]["stats"]["matches"] == 6
    assert result["routes"][0]["stats"]["verified"] == 0
    assert inference.plan("demo", lane="interactive", requests=12)["wave"] == 6
    assert inference.plan("demo", output_tokens=2000)["estimate_s"] is None
    assert inference.plan("demo", deadline=1)["action"] == "defer"
    lab.workers["lab"].model = "replacement"
    monkeypatch.setattr(config, "load", lambda: lab)
    assert inference.plan("demo")["estimate_s"] is None


def test_slow_calls_and_failures_reduce_recommendations(lab):
    record(lab, seconds=52)
    assert inference.plan("demo", requests=40)["wave"] == 2
    record(lab, n=2, ok=False)
    assert inference.plan("demo", requests=40)["wave"] == 1
    ledger.cool_down("lab", 60, "private")
    assert inference.plan("demo")["action"] == "defer"


def test_pause_stale_future_drain_and_limits(lab):
    cluster.configure("machines", 128, 128, 128, interactive=2, ttl=60)
    for available, stamp in [(None, None), (100, time.time()-100), (0, time.time()), (128, time.time()+60)]:
        if available is not None:
            cluster.report("machines", available, observed=stamp)
        assert inference.plan("demo")["action"] == "defer"
    cluster.configure("machines", 128, 128, 128, interactive=2, ttl=60)
    cluster.report("machines", 3)
    assert inference.plan("demo")["action"] == "defer"
    assert inference.plan("demo", lane="interactive")["action"] == "pilot"
    ledger.kv_set("dispatch_paused", "1")
    assert inference.plan("demo", lane="interactive")["action"] == "defer"


def test_explicit_quotes_and_budget_are_required(lab, monkeypatch):
    record(lab, "lab", seconds=8)
    record(lab, "api", seconds=1)
    assert inference.plan("demo", policy="performance")["worker"] == "lab"
    offers = [("api", 1.5, 2)]
    with pytest.raises(ValueError):
        inference.configure("demo", offers=offers, budget=2)
    with pytest.raises(ValueError):
        inference.configure("demo", policy="performance", offers=[("lab", 1, 1)], budget=1)
    inference.configure("demo", "performance", offers=offers, budget=.002047)
    assert inference.plan("demo")["worker"] == "lab"
    inference.configure("demo", "performance", offers=offers, budget=.002048)
    plan = inference.plan("demo")
    assert plan["worker"] == "api" and plan["estimated_api_usd"] == .002048
    assert inference.plan("demo", requests=2)["worker"] == "lab"
    for policy in ("local-preferred", "economy", "local-only"):
        alt = inference.plan("demo", policy=policy)
        assert alt["worker"] == "lab"
        if policy == "local-only":
            assert "api" not in [r["worker"] for r in alt["routes"]]
        else:
            assert alt["avoided_api_usd"] == .002048
    lab.providers["remote"]["base_url"] = "https://changed.invalid"
    monkeypatch.setattr(config, "load", lambda: lab)
    assert [r["worker"] for r in inference.plan("demo")["routes"]] == ["lab"]


def test_local_only_does_not_trust_a_mislabeled_url(lab, monkeypatch):
    lab.providers["gpu"]["base_url"] = "https://example.invalid"
    monkeypatch.setattr(config, "load", lambda: lab)
    assert inference.plan("demo")["routes"] == []


def test_telemetry_is_optional_fresh_and_reset_safe(lab, monkeypatch):
    cluster.configure("machines", 16, 16, 16, ttl=75)
    text = ('vllm:num_requests_running{model="private"} 1\nvllm:num_requests_waiting 0\n'
            'vllm:kv_cache_usage_perc 0.91\nDCGM_FI_DEV_GPU_UTIL 70\n')
    def values(n):
        return telemetry.parse(text + f"vllm:time_to_first_token_seconds_sum {n/2}\n"
                               f"vllm:time_to_first_token_seconds_count {n}\nvllm:generation_tokens_total {100*n}")
    sig = inference.identity(lab, lab.workers["lab"])
    now = time.time()
    def read():
        return inference.plan("demo")["routes"][0]["metrics"]
    cluster.report("machines", 12, observed=now-15, sample=(sig, values(10)))
    assert read()["ttft_ms"] is None
    cluster.report("machines", 12, observed=now-5, sample=(sig, values(15)))
    assert read()["ttft_ms"] == 500 and read()["output_tps"] == 50
    assert read()["cache_pct"] == 91 and read()["gpu_pct"] == 70
    cluster.report("machines", 12, observed=now-10)
    assert read()["ttft_ms"] == 500
    cluster.report("machines", 12, observed=now-1, sample=(sig, values(2)))
    assert read()["output_tps"] is None
    cluster.report("machines", 1)
    assert read() is None
    monkeypatch.setattr(loopback, "fetch", lambda p, path, **kw:
                        {"data": [{"id": "v1"}]} if path == "/models" else text + "vllm:kv_cache_usage_perc 0.99")
    assert loopback.sample("machines", "lab", metrics=True) == 15
    assert read()["cache_pct"] == 99 and inference.plan("demo")["wave"] == 0
    cluster.configure("machines", 16, 16, 16, ttl=75)
    assert read() is None
    assert telemetry.parse("vllm:kv_cache_usage_perc nan\nDCGM_FI_DEV_GPU_UTIL -9") == {}


def trace(tmp_path):
    file = tmp_path / "trace.json"
    file.write_text(json.dumps({"skyline": {"finished": True, "submitted": 4, "answered": 1,
        "jobs": [[str(i), 0, 720, "failed"] for i in range(3)] + [["private", 0, 20, "answered"]],
        "prompt": "do not publish", "peakServer": 4, "duration": 720, "decodes": 7200}}))
    return file


def test_replay_cli_sanitizes_and_does_not_dispatch(lab, tmp_path, capsys):
    file = trace(tmp_path)
    main(["inference", "replay", str(file), "--slots", "4"])
    result = json.loads(capsys.readouterr().out)
    wave = result["waves"][0]
    assert wave["failure_cluster_s"] == 720 and wave["trial_slots"] == 2
    assert wave["fixed_s"] == 720 and wave["trial_s"] == 1440
    assert wave["output_tps"] == 10 and result["failed"] == 3
    assert "private" not in json.dumps(result)
    assert inference.plan("demo")["replay"] is None
    main(["inference", "simulate", "--policy", "performance", "--requests", "128"])
    simulated = json.loads(capsys.readouterr().out)
    assert simulated["worker"] == "sim-cloud" and simulated["advisory"]
    assert forecast.simulate(forecast.workload(requests=128))["worker"] != "sim-cloud"
    with pytest.raises(SystemExit):
        main(["inference", "plan", "demo", "--deadline", "0"])


def test_sharing_requires_owner_and_usage_and_matching_binding(lab, tmp_path, monkeypatch):
    def login(project, scopes):
        return companion.login(companion.issue(project, "phone", "browser", scopes)["key"])[0]
    full, basic = login("demo", ["usage"]), login("demo", [])
    other = login("other", ["usage"])
    key = companion.issue("demo", "client", "mcp", ["usage"])["key"]
    assert "inference" not in companion.read(full)["usage"]
    inference.save_replay("demo", "lab", trace(tmp_path))
    inference.configure("demo", share=True, requests=128)
    assert mcp_server.inference_plan("demo")["workload"]["requests"] == 128
    assert "usage" not in companion.read(basic)
    assert "inference" not in companion.read(other)["usage"]
    info = companion.read(full)["usage"]["inference"]
    assert info["workload"]["requests"] == 128 and info["replay"]["failed"] == 3
    assert info["action"] == "pilot" and info["estimate_s"] is None
    assert all(s not in json.dumps(info) for s in ("private", "127.0", "PRIVATE_ENV", "do not publish"))
    assert companion.mcp_report(key, "usage")["inference"]["replay"] == info["replay"]
    monkeypatch.setattr(config, "load", lambda: lab)
    lab.workers["lab"].model = "new"
    assert companion.read(full)["usage"]["inference"]["routes"] == []
    assert inference.plan("demo")["replay"] is None
    inference.clear("demo")
    assert "inference" not in companion.read(full)["usage"]


@pytest.mark.parametrize("bad", ['{"a":{},"a":{}}', '{}', '{"a":{"finished":true,"jobs":[["a",1,0,"answered"]]}}',
                                 '{"a":{"finished":true,"jobs":[["a",0,NaN,"answered"]]}}',
                                 '{"bad name":{"finished":true}}', '{"a":{"finished":true,"jobs":null}}'])
def test_bad_traces_do_not_replace_history(lab, tmp_path, bad):
    file = trace(tmp_path)
    inference.save_replay("demo", "lab", file)
    file.write_text(bad)
    with pytest.raises(ValueError):
        inference.save_replay("demo", "lab", file)
    assert inference.plan("demo")["replay"]["answered"] == 1


@pytest.mark.parametrize("args", [{"requests": True}, {"input_tokens": 0}, {"deadline": 86401}, {"lane": "mock"},
                                  {"output_tokens": -1}, {"model": "bad\nmodel"}, {"policy": "bad"}])
def test_invalid_workloads_fail_closed(lab, args):
    with pytest.raises(ValueError):
        inference.plan("demo", **args)

@pytest.mark.parametrize("family,running,waiting", [
    ("dynamo", "dynamo_frontend_active_requests", "dynamo_frontend_queued_requests"),
    ("sglang", "sglang:num_running_reqs", "sglang:num_queue_reqs"),
])
def test_engine_adapter_uses_only_declared_metrics(lab, family, running, waiting, monkeypatch):
    serving = dict(engine="sglang", frontend="dynamo" if family == "dynamo" else "direct",
                   replicas=1, tp=8, context=2048, group_prefixes=True)
    lab.providers["gpu"]["serving"] = serving
    monkeypatch.setattr(config, "load", lambda: lab)
    raw = [f'{running}{{model="private"}} 4\n{waiting} 0\nvllm:num_requests_running 90']
    monkeypatch.setattr(loopback, "fetch", lambda p, path, **kw:
                        {"data": [{"id": "v1"}]} if path == "/models" else raw[0])
    cluster.configure("machines", 16, 16, 16, ttl=75)
    assert loopback.sample("machines", "lab", metrics=True) == 12
    a = inference.plan("demo", prefix_tokens=256)["routes"][0]
    assert a["serving"]["tp"] == 8 and a["metrics"]["running"] == 4
    assert "private" not in json.dumps(a)
    assert inference.plan("demo", input_tokens=2048)["action"] == "defer"
    for bad in ("", waiting + " nan", waiting + " 1"):
        raw[0] = running + " 0\n" + bad
        assert loopback.sample("machines", "lab", metrics=True) == 0
    serving["replicas"] = 0
    with pytest.raises(ValueError):
        inference.plan("demo")


def test_grouping_stable_slots_and_cache_tie_break():
    from fusionopen import serving
    rows = [dict(slot=i, prefix=p) for i, p in enumerate("abaacb")]
    assert serving.ordered(rows, {}) == rows
    assert [b["slot"] for b in serving.ordered(rows, {"serving": {"group_prefixes": True}})] == [0, 2, 3, 1, 5, 4]
    task = forecast.workload(prefix_tokens=700)
    with pytest.raises(ValueError):
        forecast.workload(prefix_tokens=1025)
    a = forecast.simulate(task)["routes"][0]
    stats = forecast.history([dict(ok=True, verified=False, duration=1, incoming=1024,
                                   outgoing=256, cached=512)] * 5, task)
    assert stats["cached_pct"] == 50
    b = a | {"worker": "zz", "stats": stats}
    assert forecast.choose(task, "local-only", [a, b], 0)["worker"] == "zz"
    assert forecast.choose(forecast.workload(), "local-only", [a, b], 0)["worker"] == a["worker"]
    b["wave"] = 0
    assert forecast.choose(task, "local-only", [a, b], 0)["worker"] == a["worker"]
