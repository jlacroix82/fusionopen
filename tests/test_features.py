"""Default and upgrade boundaries, including stale grants and already queued work."""
import json
import urllib.error

import pytest

from fusionopen import companion, config, dashboard, desktops, evidence, features, gpu, ledger, mcp_server, registry
from fusionopen.cli import main
from .test_phase3 import _post, server
from .test_studio import board, setup


def test_settings_owner_only(server, capsys):
    state = dashboard.state()
    assert len(state["features"]) == 6 and not any(v["enabled"] for v in state["features"].values())
    url = server + "/api/features"
    change = dict(name="home_devices", enabled=True)
    with pytest.raises(urllib.error.HTTPError) as wrong:
        _post(url, change, "wrong")
    assert wrong.value.code == 403
    for bad in [dict(change, enabled="true"), dict(change, name="dispatch"), dict(change, enabled=1)]:
        with pytest.raises(urllib.error.HTTPError):
            _post(url, bad, dashboard.TOKEN)
    assert _post(url, change, dashboard.TOKEN)["home_devices"]["enabled"]
    main(["features", "disable", "home_devices"])
    assert not json.loads(capsys.readouterr().out)["home_devices"]["enabled"]
    main(["features", "enable", "gpu_replay"])
    assert features.enabled("gpu_replay") and not features.enabled("desktop_control")
    ledger.kv_set("feature.gpu_replay", "yes")
    assert not features.enabled("gpu_replay")


def test_home_inventory_opt_in_keeps_compute_and_existing_rows(fo_home):
    registry.save("worker", "phone", ["compute"])
    with pytest.raises(ValueError, match="home_devices"):
        registry.save("Hall", "sensor", ["interface"])
    with pytest.raises(ValueError, match="home_devices"):
        registry.save("Hall", "phone", ["act"])
    features.change("home_devices", True)
    row = registry.save("Hall", "phone", ["sense", "interface"])
    assert registry.listing()["total"] == 2
    features.change("home_devices", False)
    assert registry.listing()["total"] == 1
    assert "Hall" not in json.dumps(mcp_server.device_registry())
    assert "act" not in mcp_server.onboard_device()["map_roles"]
    assert "appliance" not in registry.listing()["kinds"]
    with pytest.raises(ValueError):
        registry.observe(row["id"], {"battery": 80})
    features.change("home_devices", True)
    assert registry.listing(role="sense")["devices"][0]["id"] == row["id"]


def test_old_browser_and_mcp_media_permissions_suspend(fo_home, tmp_path):
    config.save_projects({"test": config.Project("test", tmp_path)})
    with pytest.raises(ValueError, match="media_sharing"):
        companion.issue("test", "tablet", "browser", ["media"])
    features.change("media_sharing", True)
    key = companion.issue("test", "tablet", "browser", ["media", "usage"])["key"]
    mcp = companion.issue("test", "client", "mcp", ["media"])["key"]
    sid = companion.login(key)[0]
    features.change("media_sharing", False)
    info = companion.read(sid)
    assert info["scopes"] == ["usage"] and "media" not in info
    with pytest.raises(PermissionError):
        companion.mcp_report(mcp, "media")
    with pytest.raises(PermissionError):
        companion.capture(sid, "guess")
    with pytest.raises(ValueError, match="media_sharing"):
        companion.publish("test", "guess", "test")
    features.change("media_sharing", True)
    assert "media" in companion.read(sid)


def test_game_evidence_off_before_read(fo_home, tmp_path):
    with ledger.db(write=True) as db:
        db.execute("insert into experiments values ('race',?,'godot-race',0)", (str(tmp_path),))
    assert not evidence.names()
    with pytest.raises(ValueError, match="game_evidence"):
        evidence.status("race")
    features.change("game_evidence", True)
    assert evidence.names() == ["race"]


def test_replay_and_desktop_locks_are_independent(setup):
    bid = board()
    def register(source):
        return gpu.register("desk", bid, source, 120, 80, "course", "camera", [0])
    with pytest.raises(ValueError, match="gpu_replay"):
        register("engine")
    with pytest.raises(ValueError, match="desktop_control"):
        desktops.import_profile("desk")
    features.change("gpu_replay", True)
    with pytest.raises(ValueError, match="desktop_control"):
        register("noca")
    features.change("desktop_control", True)
    session = gpu.connect(register("noca"))
    gpu.benchmark("desk")
    features.change("desktop_control", False)
    assert not gpu.listing() and not gpu.plan(bid)["selected"] and gpu.claim("desk", session) is None
    with pytest.raises(ValueError, match="desktop_control"):
        gpu.benchmark("desk")
    features.change("desktop_control", True)
    assert gpu.history(bid)[0]["state"] == "cancelled"
    gpu.benchmark("desk")
    run = gpu.claim("desk", session)
    with pytest.raises(ValueError, match="active replay"):
        features.change("gpu_replay", False)
    gpu.failed("desk", session, run["id"])
    features.change("gpu_replay", False)
    assert not gpu.listing() and not gpu.history(bid)
    with pytest.raises(ValueError, match="gpu_replay"):
        mcp_server.gpu_plan(bid)


def test_studio_capture_workflow_hidden_without_affecting_project_checks(setup):
    from fusionopen import visual, studio, continuity
    bid = board()
    with pytest.raises(ValueError, match="visual_qa"):
        visual.sample_file(bid, "unused", "test", "camera", [0])
    with pytest.raises(ValueError, match="visual_qa"):
        visual.compare(bid, "a", "b", "measure")
    with pytest.raises(ValueError, match="visual_qa"):
        continuity.preview("anything", "before")
    assert studio.report(bid)["visual"] == dict(takes=[], reviews=[], checks=[])
