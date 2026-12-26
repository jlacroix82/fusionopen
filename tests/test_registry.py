"""Identity, private annotations, live status and launch-time safety across both queues."""
import json
import secrets
import sys
import time
import urllib.error
from types import SimpleNamespace

import pytest

from fusionopen import dashboard, gpu, hardware, ledger, mcp_server, registry, relay, runner, team
from fusionopen.cli import main
from .test_gpu import ready
from .test_hardware import pair, report
from .test_phase3 import _post, server
from .test_studio import board, setup


@pytest.fixture(autouse=True)
def enable_home_devices(fo_home):
    from fusionopen import features
    features.change("home_devices", True)


def profile(did, revision=0, access="approved", roles=None, **kwargs):
    return registry.save("lab", "server", roles or ["compute"], access=access, id=did,
                         revision=revision, **kwargs)


def test_private_map_is_separate_from_pairing(setup):
    token, did = pair(report())
    node = registry.save("lab", "phone", ["sense", "interface", "act"], features=["motion"],
                         notes="private reminder", location="Private room")
    registry.observe(node["id"], {"battery": 77})
    assert node["id"] != did
    page = registry.listing(role="sense", query="private room")
    assert page["total"] == 1 and page["devices"][0]["restriction"] == "map only"
    assert page["devices"][0]["signal"]["fresh"] and not page["devices"][0]["online"]
    public = json.dumps(mcp_server.device_registry())
    state = json.dumps(dashboard.state())
    assert "driver" not in public
    for value in (token, "Private room", "private reminder", "battery", "secret_hash"):
        assert value not in public and value not in state
    assert "motion" in public and len(registry.listing()["devices"]) == 2
    with pytest.raises(ValueError):
        profile(node["id"], 1)
    with pytest.raises(ValueError):
        team.draft("demo", "build", "job", "test", target=node["id"])
    assert team.hardware_plan("demo", "build")["recommended"] == did
    assert registry.remove(**node)["removed"] == node["id"]
    with pytest.raises(ValueError):
        registry.observe(node["id"], {})
    with ledger.db() as db:
        assert not db.execute("select * from device_signals").fetchall()


def test_upgrade_approval_revision_and_revocation(setup):
    token = secrets.token_hex(32)
    p = team.enroll("lab", "demo", ["probe"], token)
    did = p["id"]
    assert not registry.listing()["total"]
    with pytest.raises(ValueError):
        profile(did)
    assert relay.dispatch("poll", token, {"vitals": {"cpu": 88}}) == {"state": "pending"}
    team.approve(did, p["code"])
    row = registry.listing()["devices"][0]
    assert row["revision"] == 0 and not row["signal"] and row["access"] == "approved"
    assert not row["online"] and not row["hardware_shared"]
    profile(did, access="paused")
    with pytest.raises(ValueError, match="changed"):
        profile(did)
    with pytest.raises(ValueError, match="paired"):
        registry.remove(did, 1)
    registry.observe(did, {"battery": 80})
    team.revoke(did)
    assert not registry.listing()["total"]
    with ledger.db() as db:
        for table in ("device_registry", "device_signals"):
            assert not db.execute("select 1 from " + table).fetchone()
    with pytest.raises(PermissionError):
        relay.dispatch("poll", token, {"vitals": {"cpu": 10}})


def test_conversational_onboarding_separates_mapping_and_dispatch(setup):
    ledger.kv_set("worker_endpoint", json.dumps(dict(url="https://127.0.0.1:3333", pin="b"*64)))
    assert "sense" in mcp_server.onboard_device()["map_roles"]
    mapped = mcp_server.onboard_device(role="sense")
    assert mapped["access"] == "map only" and "command" not in mapped
    assert not registry.listing()["total"]
    assert "--share-vitals" not in mcp_server.onboard_device("demo", "probe")["command"]
    invite = mcp_server.onboard_device("demo", "probe", share_vitals=True)
    assert all("--share-vitals" in invite[key] for key in ("command", "resume"))
    _, did = pair(tags=("probe",))
    profile(did, access="paused")
    assert mcp_server.onboard_device("demo", "probe", did)["state"] == "restricted"


def test_dashboard_catalog_is_owner_only(server):
    url = server + "/api/registry/"
    for op in ("list", "save", "remove", "observe"):
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post(url + op, {}, "wrong")
        assert exc.value.code == 403
    payload = dict(name="Meter", kind="sensor", roles=["sense"], location="Garage")
    node = _post(url + "save", payload, dashboard.TOKEN)
    _post(url + "observe", dict(id=node["id"], sample={"battery": 88}), dashboard.TOKEN)
    entry = _post(url + "list", {"query": "garage"}, dashboard.TOKEN)["devices"][0]
    assert entry["signal"]["sample"] == {"battery": 88}
    _post(url + "remove", node, dashboard.TOKEN)
    assert not registry.listing()["total"]


@pytest.mark.parametrize("sample", [
    {"cpu": -1}, {"battery": 101}, {"battery": True}, {"power": "yes"}, {"temperature": 1000},
    {"network": "ssid"}, {"network": None}, {"time": 0}, {"id": "other"}, {"command": "build"}, [],
])
def test_invalid_signal_or_limit(fo_home, sample):
    node = registry.save("A", "phone", ["compute"])
    with pytest.raises(ValueError):
        registry.observe(node["id"], sample)
    with pytest.raises(ValueError):
        registry.save("B", "tablet", ["interface"], limits=sample)
    assert registry.listing()["total"] == 1


def test_stale_and_partial_readings_do_not_change_hardware(setup):
    token, did = pair(report(observed=int(time.time()) - 5 * 365 * 86400))
    profile(did, limits={"battery": 40, "power": "plugged", "temperature": 70, "cpu": 60, "network": "wifi"})

    def reason():
        return team.hardware_plan("demo", "build", tool="git")["devices"][0]["reason"]

    assert reason() == "fresh status required"
    ok = dict(battery=40, cpu=60, temperature=70, power="plugged", network="wifi")
    for change, expected in [({}, "eligible"), ({"power": "battery"}, "requires plugged"),
                             ({"cpu": 61}, "cpu too high"), ({"temperature": 71}, "temperature too high"),
                             ({"network": "cellular"}, "requires wifi"), ({"battery": 39}, "battery too low"),
                             ({"network": "offline"}, "reported offline")]:
        registry.observe(did, ok | change)
        assert reason() == expected
    registry.observe(did, {"battery": 88})
    assert reason() == "power unknown"
    registry.observe(did, ok)
    with ledger.db(write=True) as db:
        db.execute("update device_signals set received=received-?", (registry.TTL,))
    assert reason() == "fresh status required"
    assert not registry.listing()["devices"][0]["signal"]["fresh"]
    assert registry.listing()["devices"][0]["hardware_shared"]
    assert team.exchange(token, "poll")["state"] == "idle"
    assert reason() == "fresh status required"


def test_runner_signals_are_opt_in_bound_and_checked_again_at_launch(setup, monkeypatch):
    token, did = pair()
    other, other_id = pair()
    profile(did, limits={"battery": 50})
    rid = team.draft("demo", "build", "compile", "test", target=did)
    team.decide(rid, "release")
    for op, body in [("observe", {}), ("poll", {"vitals": {"battery": 100}, "id": did}),
                     ("poll", {"vitals": {"battery": 100, "id": did}})]:
        with pytest.raises(ValueError):
            relay.dispatch(op, other, body)
    relay.dispatch("poll", other, {"vitals": {"battery": 99}})
    assert registry.listing(query=other_id)["devices"][0]["signal"]["source"] == "runner"
    monkeypatch.setattr(relay, "call", lambda p, op, **kw: relay.dispatch(op, token, kw))
    samples = iter([{"battery": 76}, {"battery": 49}])
    monkeypatch.setattr(runner, "_vitals", lambda: next(samples))
    assert runner.once({}) == "idle"
    assert team.snapshot()["requests"][0]["waiting_for"] == "device policy or fresh status"
    assert runner.once({}, share_vitals=True) == "paused"
    assert team.read(rid)["state"] == "queued"
    assert team.hardware_plan("demo", "build")["recommended"] == other_id
    assert registry.listing(query=did)["devices"][0]["signal"]["sample"] == {"battery": 49}


def test_vitals_have_no_host_details(monkeypatch):
    battery = SimpleNamespace(percent=79.6, power_plugged=True)
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(cpu_percent=lambda interval: 35.1,
                                                               sensors_battery=lambda: battery))
    assert runner._vitals() == dict(battery=80, power="plugged", cpu=35)


def test_roles_can_only_restrict_existing_permissions(setup):
    token, did = pair(tags=("build", "probe"))
    profile(did, roles=["act", "sense"], features=["sync-check"])
    assert not team.hardware_plan("demo", "build")["recommended"]
    profile(did, 1, access="probe")
    assert team.hardware_plan("demo", "probe")["recommended"] == did
    assert not team.hardware_plan("demo", "build")["recommended"]
    assert not team.hardware_plan("demo", "sync-check")["recommended"]
    rid = team.draft("demo", "probe", "probe", "reach", target=did)
    team.decide(rid, "release")
    claim = team.exchange(token, "poll")
    profile(did, 2, access="paused")
    assert team.exchange(token, "launch", turn=claim["turn"], lease=claim["lease"]) == {"state": "paused"}
    assert team.exchange(token, "poll")["state"] == "idle"


def test_linked_station_honors_policy_at_preview_and_claim(setup, tmp_path):
    _, did = pair()
    bid = board()
    session = ready(bid, "lab")
    path = tmp_path / "hardware.json"
    path.write_text(json.dumps(report()))
    hardware.bind(did, path, "lab")
    profile(did, limits={"cpu": 80})
    assert not gpu.plan(bid)["selected"]
    with pytest.raises(ValueError):
        gpu.benchmark("lab")
    registry.observe(did, {"cpu": 12})
    assert gpu.plan(bid)["selected"] == "lab"
    gpu.assign(bid)
    registry.observe(did, {"cpu": 99})
    assert gpu.claim("lab", session) is None
    assert gpu.plan(bid)["stations"][0]["reason"] == "cpu too high"


def test_paging_validation_and_owner_cli(fo_home, capsys):
    for i in range(3):
        main(["registry", "save", f"meter-{i}", "--role", "sense", "--kind", "sensor"])
    capsys.readouterr()
    main(["registry", "list", "--limit", "2"])
    page = json.loads(capsys.readouterr().out)
    assert page["total"] == 3 and page["next"] == 2
    last = mcp_server.device_registry(offset=2)
    assert last["next"] is None and last["devices"][0]["name"] == "meter-2"
    ref = page["devices"][0]
    main(["registry", "observe", ref["id"], '{"battery": 75}'])
    main(["registry", "remove", ref["id"], "--revision", "1"])
    assert registry.listing()["total"] == 2
    for kwargs in ({"limit": 51}, {"offset": -1}, {"role": "secret"}, {"kind": "unknown"}):
        with pytest.raises(ValueError):
            registry.listing(**kwargs)
    with pytest.raises(ValueError):
        registry.save("device", "tablet", ["act"], features=["run scripts"])
    with pytest.raises(ValueError):
        registry.save("device", "tablet", ["execute"])
