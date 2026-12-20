"""Portable worker lifecycle, fixed operations, isolation, and interruption handling."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import secrets
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error

from PIL import Image
import pytest

from fusionopen import config, dashboard, edge, ledger, mcp_server, onboarding, registry, relay, team
from fusionopen.cli import main
from .test_phase3 import _post, server


@pytest.fixture
def lab(fo_home, monkeypatch):
    config.save_projects({"demo": config.Project("demo", fo_home, isolation="none")})
    ledger.kv_set("worker_endpoint", json.dumps(dict(url="https://127.0.0.1:1234", pin="a"*64)))
    monkeypatch.setattr(edge, "call", lambda p, op, **kw: relay.dispatch(op, p["token"], kw))
    return fo_home


def issue():
    return onboarding.issue("demo", list(edge.TASKS))


def connect(profile="pad", measure=True):
    result = edge.pair(issue()["code"], profile, profile, measure)
    path = edge._path(profile)
    peer = json.loads(path.read_text())
    team.approve(peer["id"], result["code"])
    return peer, path


def draft(peer, capability="edge-frames", text="[12, 14, 21]"):
    rid = team.draft("demo", capability, text, "review", target=peer["id"] if peer else None)
    team.decide(rid, "release")
    return rid


def launch(peer):
    job = edge.call(peer, "poll")
    ref = {k: job[k] for k in ("turn", "lease")}
    assert edge.call(peer, "launch", **ref) == {"state": "running"}
    return job["task"], ref


def lapse():
    with ledger.db(write=True) as db:
        db.execute("update remote_turns set seen=0 where state in ('reserved','running')")
    team.snapshot()


def test_invite_private_scope_and_separate_approval(lab):
    invitation = issue()
    data = edge.decode(invitation["code"])
    assert data["capabilities"] == sorted(edge.TASKS)
    assert not ({"token", "name", "secret_hash", "approval"} & data.keys())
    assert data["invite"] not in json.dumps(dashboard.state())
    with ledger.db() as db:
        assert data["invite"] not in str(tuple(db.execute("select * from edge_invites").fetchone()))
    bad = dict(data, capabilities=["probe"])
    with pytest.raises(PermissionError):
        edge.pair(edge.VERSION + json.dumps(bad), "test", "pad")
    assert not edge._path("pad").exists()
    result = edge.pair(invitation["code"], "pad", "pad")
    peer = json.loads(edge._path("pad").read_text())
    assert data["invite"] not in json.dumps(peer)
    assert peer["token"] not in json.dumps(dashboard.state())
    assert edge.wake(peer, edge._path("pad")) == "pending"
    assert not registry.listing()["devices"]
    assert not onboarding.status(invitation["id"])["remaining"]
    with pytest.raises(ValueError):
        team.approve(peer["id"], "bad")
    team.approve(peer["id"], result["code"])
    with pytest.raises(PermissionError):
        edge.pair(invitation["code"], "another", "two")
    assert not edge._path("two").exists()
    row = mcp_server.device_registry()["devices"][0]
    assert row["hardware_shared"] and row["edge"]["sleeping"]
    assert set(row["edge"]["microseconds"]) == {"edge-text", "edge-frames"}
    assert row["paired"] and not row["online"]
    assert "command" not in mcp_server.onboard_device(role="edge")
    assert "fo-edge.py" in mcp_server.onboard_device("demo", "edge", peer["id"])["ask"]


def test_concurrent_redeem_is_atomic(lab):
    code = issue()["code"]

    def attempt(n):
        try:
            return edge.pair(code, str(n), str(n), False)["id"]
        except PermissionError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(bool(i) for i in pool.map(attempt, range(4))) == 1
    assert len(team.snapshot()["devices"]) == 1


def test_expiry_cancel_and_endpoint_rotation(lab):
    a, b, c = issue(), issue(), issue()
    assert onboarding.cancel(a["id"]) == {"cancelled": True}
    with ledger.db(write=True) as db:
        db.execute("update edge_invites set expires=0 where id=?", (b["id"],))
    for item in (a, b):
        with pytest.raises(PermissionError):
            edge.pair(item["code"], "pad", "pad", False)
    ledger.kv_set("worker_endpoint", json.dumps(dict(url="https://127.0.0.1:4321", pin="a"*64)))
    with pytest.raises(PermissionError):
        edge.pair(c["code"], "pad", "pad", False)
    assert not team.snapshot()["devices"]


@pytest.mark.parametrize("change", [
    {"url": "http://127.0.0.1:5555"}, {"url": "https://example.org:443"}, {"url": "https://100.80.1.1:443/p"},
    {"capabilities": ["hermes", "probe"]}, {"expires": 0}, {"pin": "bad"}, {"project": "line\nbreak"},
    {"invite": None}, {"executable": "no"},
])
def test_reject_unexpected_invite_before_contact(lab, change):
    data = edge.decode(issue()["code"])
    with pytest.raises(ValueError):
        edge.decode(edge.VERSION + json.dumps(data | change))


def test_private_pairing_and_measurement_controls(lab):
    peer, path = connect(measure=False)
    assert "token" not in json.dumps(mcp_server.device_registry())
    device = registry.listing()["devices"][0]
    assert not device["hardware_shared"] and device["edge"]["microseconds"] is None
    with pytest.raises(ValueError):
        edge.call(peer, "edge-benchmark", benchmark={"edge-text": 10, "edge-frames": True})
    for seconds in (-1, 5, 90000, True):
        with pytest.raises(ValueError):
            edge.call(peer, "edge-sleep", seconds=seconds)
    main(["edge", "benchmark", "--publish", "--profile", "pad"])
    device = registry.listing()["devices"][0]
    assert device["edge"]["microseconds"] and not device["online"]
    assert not device["hardware_shared"]
    team.revoke(peer["id"])
    assert not registry.listing()["devices"]
    with pytest.raises(PermissionError):
        edge.wake(peer, path)
    with ledger.db() as db:
        assert not db.execute("select * from edge_profiles").fetchall()


def test_sleep_is_scheduled_and_never_breaks_policy(lab):
    peer, path = connect()
    assert team.hardware_plan("demo", "edge-text")["on_wake"] == peer["id"]
    assert not team.hardware_plan("demo", "edge-text")["recommended"]
    rid = draft(peer)
    assert team.snapshot()["requests"][0]["waiting_for"] == "next worker wake"
    registry.save("pad", "phone", ["compute"], access="approved", limits={"battery": 50}, id=peer["id"])
    assert team.hardware_plan("demo", "edge-frames")["on_wake"] is None
    assert edge.wake(peer, path) == "idle"
    registry.observe(peer["id"], {"battery": 78})
    claim = edge.call(peer, "poll")
    assert set(claim["task"]) == {"need", "id", "project", "capability", "revision"}
    registry.observe(peer["id"], {"battery": 31})
    ref = {k: claim[k] for k in ("turn", "lease")}
    assert edge.call(peer, "launch", **ref)["state"] == "paused"
    assert team.read(rid)["state"] == "queued"
    registry.observe(peer["id"], {"battery": 90})
    main(["edge", "run", "--profile", "pad"])
    assert team.read(rid)["state"] == "review"
    assert json.loads(team.read(rid)["evidence"])["over_60fps_budget"] == 1
    assert not team.snapshot()["devices"][0]["online"]
    edge.call(peer, "edge-sleep", seconds=300)
    assert registry.listing()["devices"][0]["edge"]["next_wake"] > time.time() + 200


def test_verified_results_no_extra_data(lab):
    peer, path = connect()
    rid = draft(peer, "edge-text", "red blue\ngreen")
    task, ref = launch(peer)
    with pytest.raises(PermissionError):
        edge.call(peer, "edge-sleep", seconds=0)
    for report in ({"outcome": "handoff"}, {"outcome": "done", "evidence": "forged"}):
        with pytest.raises(ValueError):
            edge.call(peer, "finish", report=report, **ref)
    good = edge._perform(peer, task, ref["turn"])
    assert edge.call(peer, "finish", report=good, **ref)["state"] == "received"
    assert json.loads(team.read(rid)["evidence"])["words"] == 3
    with pytest.raises(ValueError):
        edge._perform(peer, dict(task, capability="hermes"), "turn")
    with pytest.raises(ValueError):
        edge._perform(peer, dict(task, project="other"), "turn")
    draft(peer, "probe", "this text should stay private")
    probe = edge.call(peer, "poll")["task"]
    assert set(probe) == {"id", "project", "capability", "revision"}


def test_retry_lost_receipt_without_second_run(lab, monkeypatch):
    peer, path = connect()
    rid = draft(peer)
    send = edge.call
    calls = []

    def fail_ack(p, op, **body):
        calls.append(op)
        result = send(p, op, **body)
        if op == "finish" and calls.count(op) == 1:
            raise ConnectionError("interrupted")
        return result

    monkeypatch.setattr(edge, "call", fail_ack)
    with pytest.raises(ConnectionError):
        edge.wake(peer, path)
    assert path.with_suffix(".result").exists() and team.read(rid)["state"] == "review"
    assert edge.wake(peer, path) == "received"
    assert not path.with_suffix(".result").exists()
    assert calls == ["poll", "launch", "finish", "finish"]


def test_lost_turn_is_bounded_and_stale_result_rejected(lab):
    peer, path = connect()
    rid = draft(peer)
    edge.call(peer, "poll")
    lapse()
    assert team.read(rid)["state"] == "queued"
    first, ref = launch(peer)
    lapse()
    assert team.read(rid)["state"] == "queued"
    launch(peer)
    stale = edge._perform(peer, first, ref["turn"])
    assert edge.call(peer, "finish", report=stale, **ref)["state"] == "expired"
    assert team.read(rid)["state"] == "running"
    lapse()
    launch(peer)
    lapse()
    assert team.read(rid)["state"] == "held"
    assert edge.wake(peer, path) == "idle"


def test_regular_worker_never_opts_in_by_capability_name(lab):
    token = secrets.token_hex(32)
    grant = team.enroll("classic", "demo", ["probe", "edge-frames"], token)
    team.approve(grant["id"], grant["code"])
    for op, body in (("edge-sleep", {"seconds": 0}), ("edge-benchmark", {"benchmark": edge.benchmark()})):
        with pytest.raises(PermissionError):
            relay.dispatch(op, token, body)
    assert team.hardware_plan("demo", "edge-frames")["devices"][0]["reason"] == "requires a portable worker"
    rid = draft(grant, "probe")
    launch({"token": token})
    lapse()
    assert team.read(rid)["state"] == "uncertain"


def test_measurements_only_break_eligible_ties(lab):
    for name, perf in (("slow", 120), ("fast", 25)):
        peer, _ = connect(name)
        edge.call(peer, "edge-benchmark", benchmark={"edge-frames": perf, "edge-text": 10})
    assert team.hardware_plan("demo", "edge-frames")["on_wake"] == peer["id"]
    edge.call(peer, "poll")
    assert team.hardware_plan("demo", "edge-frames")["recommended"] == peer["id"]
    assert team.hardware_plan("demo", "hermes")["recommended"] is None


@pytest.mark.parametrize("text", ["[]", "[true]", "[NaN]", "{}", "[0]", "[60001]", json.dumps([1]*257)])
def test_frame_input_must_be_bounded_numeric_array(text):
    with pytest.raises(ValueError):
        edge.analyze("edge-frames", text)


def test_dashboard_private_invite_and_qr(lab, server):
    url = server + "/api/edge/"
    for op in ("invite", "worker", "cancel", "status"):
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post(url + op, {}, "wrong")
        assert exc.value.code == 403
    payload = dict(project="demo", capabilities=["probe", "edge-text"])
    issued = _post(url + "invite", payload, dashboard.TOKEN)
    with Image.open(io.BytesIO(base64.b64decode(issued["qr"]))) as img:
        assert img.format == "PNG" and img.width == img.height and img.width > 200
    ref = {"id": issued["id"]}
    assert _post(url + "status", ref, dashboard.TOKEN)["remaining"] > 0
    assert _post(url + "cancel", ref, dashboard.TOKEN)["cancelled"]
    assert _post(url + "status", ref, dashboard.TOKEN)["remaining"] == 0


def test_portable_export_and_file_pairing(lab, tmp_path, capsys):
    worker = tmp_path / "fo-edge.py"
    main(["edge", "export", str(worker)])
    result = subprocess.check_output([sys.executable, "-I", "-S", str(worker), "benchmark"], text=True)
    assert set(json.loads(result)["microseconds"]) == set(edge.TASKS[1:])
    invitation = tmp_path / "invite.txt"
    main(["edge", "invite", "demo", "--file", str(invitation)])
    code = invitation.read_text()
    main(["edge", "pair", "--name", "example", "--file", str(invitation), "--yes"])
    assert edge.decode(code)["invite"] not in capsys.readouterr().out
    assert len(team.snapshot()["devices"]) == 1
    with pytest.raises(SystemExit):
        main(["edge", "invite", "demo", "--file", str(invitation)])
    assert invitation.read_text() == code


@pytest.mark.skipif(not shutil.which("openssl"), reason="requires openssl for ephemeral certificate")
def test_exported_script_with_real_tls(lab, tmp_path):
    cert, key = tmp_path / "cert", tmp_path / "key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost"],
                   check=True, capture_output=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    worker, file = tmp_path / "edge.py", tmp_path / "invite.txt"
    main(["edge", "export", str(worker)])
    with relay.Relay(("127.0.0.1", 0), relay.WorkerHandler) as server:
        server.context = ctx
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
            ledger.kv_set("worker_endpoint", json.dumps(dict(url=f"https://127.0.0.1:{server.server_port}", pin=pin)))
            file.write_text(issue()["code"], encoding="ascii")
            command = [sys.executable, "-I", "-S", str(worker)]
            output = subprocess.check_output(command + ["pair", "--file", str(file), "--name", "pad", "--yes"],
                                             text=True, timeout=20)
            did = team.snapshot()["devices"][0]["id"]
            assert did in output and "FO15:" not in output
            team.approve(did, output.split("enter code ")[1].split()[0])
            for tag in ("probe", "edge-frames"):
                rid = draft({"id": did}, tag)
                assert "received" in subprocess.check_output(command + ["run"], text=True, timeout=20)
                assert team.read(rid)["state"] == "review"
            row = team.snapshot()["devices"][0]
            assert row["verified"] and not row["online"] and row["spec"]["edge"]["sleeping"]
        finally:
            server.shutdown()
            thread.join()
