"""In-process scheduling with isolated ledgers. No model or GPU is required."""
import json
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from fusionopen import (cluster, config, coordinator as queue, dashboard, engine, fleet, ledger,
                        loopback, mcp_server, team)
from fusionopen.adapters.base import Result
from fusionopen.cli import main
from fusionopen.orchestrator import Plan

from .conftest import write_config


@pytest.fixture
def lab(fo_home, tmp_path):
    write_config(fo_home, {
        "model": dict(type="api", provider="local", model="test", pool="lab"),
        "large": dict(type="api", provider="local", model="test", pool="lab", units=2),
        "offline": dict(type="api", provider="local", model="second", pool="second"),
        "ordinary": dict(type="cli", command=["echo", "{prompt}"]),
        "writer": dict(type="cli", command=["echo", "{prompt}"], pool="lab"),
    }, rules=[], extra={"providers":{"local":{"kind":"loopback","base_url":"http://127.0.0.1:1/v1"}}})
    config.save_projects({n: config.Project(n, tmp_path / n, isolation='none') for n in ["game", "models"]})
    cluster.configure("lab", 8, 4, 4, interactive=1)
    return config.load()


def submit(cfg, worker="model", project="game", **kwargs):
    return queue.request(cfg, "What should we test?", project, workers=[worker], **kwargs)


def test_shared_budget_across_services_and_interactive_headroom(lab):
    for _ in range(12):
        submit(lab, lane="batch", priority=10)
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = list(pool.map(lambda _: queue.claim(), range(12)))
    assert len([j for j in jobs if j]) == 3
    assert cluster.status()["pools"][0]["batch_free"] == 0
    assert all("interactive" in j["waiting_for"] for j in queue.snapshot()["jobs"] if j["state"] == "queued")
    rid = submit(lab, priority=-10)
    assert queue.claim()["id"] == rid
    assert not queue.claim()
    assert mcp_server.cluster_status()["pools"][0]["used"] == 4
    with ledger.db(write=True) as con:
        con.execute("update jobs set heartbeat=1 where id=?", (rid,))
    assert not queue.claim() and queue.get(rid)["state"] == "uncertain"
    assert cluster.status()["pools"][0]["used"] == 4
    queue.retire(rid)
    assert cluster.status()["pools"][0]["free"] == 1


def test_project_fairness_priority_and_blocked_route(lab):
    blocked = submit(lab, "offline", priority=10)
    first = submit(lab)
    second = submit(lab)
    other = submit(lab, project="models")
    assert queue.claim()["id"] == first
    assert queue.claim()["id"] == other
    assert queue.claim()["id"] == second
    assert "configure" in queue.get(blocked)["waiting_for"]
    assert queue.claim() is None


def test_lanes_are_stable_and_manual_worker_exclusion(lab):
    rid = submit(lab, key="a", lane="batch")
    with pytest.raises(ValueError, match="different"):
        submit(lab, key="a")
    assert queue.get(rid)["lane"] == "batch"
    with pytest.raises(ValueError, match="loopback"):
        queue.request(lab, "What is the status?", workers=["model", "ordinary"])
    now = submit(lab, priority=-9)
    assert queue.claim()["id"] == now
    with pytest.raises(ValueError, match="lane"):
        submit(lab, lane="rogue")
    # Stateless prompts may overlap. Projects with file-writing CLIs stay exclusive.
    edit = queue.request(lab, "Edit this", "game", workers=["writer"])
    assert queue.claim(edit)
    other = queue.request(lab, "Edit that", "game", workers=["ordinary"])
    assert queue.claim(other) is None
    assert "Checkout" in queue.get(other)["waiting_for"]
    assert queue.claim(rid)


def test_day_night_signals_and_unchanged_reservations(lab):
    cluster.configure("lab", 8, 3, 7, interactive=1, reserved=2, ttl=30)
    with ledger.db() as db:
        assert fleet.pools(db, 100)[0]["signal"] == "waiting"
    cluster.report("lab", 7, observed=100)
    cluster.report("lab", 0, observed=90)
    for hour, expected in [(21, 3), (22, 6), (0, 6), (6, 6), (7, 3)]:
        with pytest.MonkeyPatch.context() as patch, ledger.db() as db:
            patch.setattr(cluster.time, "localtime", lambda _, h=hour: SimpleNamespace(tm_hour=h))
            assert fleet.pools(db, 129)[0]["free"] == expected
            assert fleet.pools(db, 130)[0]["free"] == 0
            assert fleet.pools(db, 99)[0]["free"] == 0
    rid = submit(lab, "large")
    assert queue.claim() is None
    cluster.report("lab", 2)
    assert queue.claim()["id"] == rid
    cluster.report("lab", 0)
    p = cluster.status()["pools"][0]
    assert p["signal"] == "draining" and p["free"] == 0 and p["used"] == 2
    with pytest.raises(ValueError):
        fleet.set_pool("lab", 8, 7)


def test_all_or_nothing_and_peer_competition(lab):
    cluster.configure("second", 1, 1, 1, interactive=0, ttl=30)
    job = queue.submit(lab, Plan("review", "cascade", ["model", "offline"], "standard", "explicit"),
                       None, "Review the plan")
    assert not queue.claim()
    assert not any(p["used"] for p in cluster.status()["pools"])
    token = secrets.token_hex(32)
    invite = team.enroll("test", "game", ["hermes"], token, spec=fleet.spec(pool="lab"))
    team.approve(invite["id"], invite["code"])
    handoff = team.draft("game", "hermes", "Review", "evidence", requirements={"pool":"lab","units":3})
    team.decide(handoff, "release")
    assert team.exchange(token, "poll")["state"] == "reserved"
    cluster.report("second", 1)
    assert queue.claim()["id"] == job
    assert [p["used"] for p in cluster.status()["pools"]] == [4, 1]
    assert not queue.claim(submit(lab))


def test_usage_is_separate_from_test_evidence(lab, monkeypatch):
    monkeypatch.setattr(engine, "run_worker", lambda *a, **kw: Result(
        "model", True, "OK", meta={"usage": {"total_tokens": 42}}))
    rid = submit(lab)
    assert queue.perform(queue.claim()).status == "answered"
    assert queue.get(rid)["tokens"] == 42
    s = cluster.status()
    assert s["pools"][0]["used"] == 0
    assert s["last_hour"] == dict(completed=1, answered=1, failed=0, verified=0, tokens=42, measured_calls=1)


def test_explicit_opt_in_cli_and_dashboard(lab, capsys):
    main(["cluster", "set", "lab", "--day", "3", "--night", "4", "--capacity", "6", "--ttl", "20"])
    assert json.loads(capsys.readouterr().out)["pools"][0]["signal"] == "waiting"
    main(["cluster", "report", "lab", "--available", "3"])
    assert json.loads(capsys.readouterr().out)["pools"][0]["free"] == 3
    r = dashboard._start_task(dict(task="What is next?", lane="batch", workers="model"))
    assert queue.get(r["id"])["lane"] == "batch"
    assert dashboard.state()["team"]["pools"][0]["batch_free"] == 2
    assert queue.get(queue.request(lab, "What is next?"))["plan"]["workers"] == ["ordinary"]
    for change in ({"ttl": -1}, {"night_start": 7}, {"interactive": True}, {"reserved": 9}):
        with pytest.raises(ValueError):
            cluster.configure("lab", 8, 4, 5, **change)


def test_loopback_probe_and_queue(lab, fo_home):
    calls, requests = [], []

    class Local(BaseHTTPRequestHandler):
        def reply(self, body):
            calls.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/metrics":
                self.reply(b'vllm:num_requests_running{engine="0"} 5.0\nvllm:num_requests_waiting 0\n')
            else:
                self.reply(b'{"data":[{"id":"test"}]}')

        def do_POST(self):
            # A close with unread request bytes can reset the socket on macOS.
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.reply(b'{"choices":[{"message":{"content":"result"}}],"usage":{"total_tokens":7}}')

    with ThreadingHTTPServer(("127.0.0.1", 0), Local) as local:
        threading.Thread(target=local.serve_forever, daemon=True).start()
        try:
            p = fo_home / "config.yaml"
            p.write_text(p.read_text().replace("127.0.0.1:1/", f"127.0.0.1:{local.server_port}/"))
            cluster.configure("lab", 8, 8, 8, ttl=60)
            assert loopback.sample("lab", "model", metrics=True) == 3
            assert calls == ["/v1/models", "/metrics"]
            submit(config.load())
            assert queue.perform(queue.claim()).status == "answered"
            assert calls == ["/v1/models", "/metrics", "/v1/chat/completions"]
            assert requests == [{"model": "test", "messages": [
                {"role": "user", "content": "What should we test?"}], "stream": False}]
        finally:
            local.shutdown()
    assert loopback.sample("lab", "model") == 0
    assert cluster.status()["pools"][0]["signal"] == "draining"
    for url in ("https://example.org/v1", "http://token@127.0.0.1/v1", "http://192.0.2.1/v1"):
        with pytest.raises(ValueError):
            loopback.fetch({"base_url":url}, "/models")
    assert loopback.headroom("vllm:num_requests_running 0\nvllm:num_requests_waiting 1", 8) == 0
    with pytest.raises(ValueError):
        loopback.headroom("vllm:num_requests_running 0", 8)
