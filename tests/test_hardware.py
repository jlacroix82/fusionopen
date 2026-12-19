import json
import secrets
import time
from types import SimpleNamespace

import pytest

from fusionopen import (config, coordinator, dashboard, fleet, gpu, hardware, ledger, mcp_server,
                        orchestrator, relay, team)
from fusionopen.cli import main
from .conftest import write_config
from .test_gpu import ready
from .test_studio import board, setup


def report(**overrides):
    return dict(system="linux", arch="arm64", threads=20, ram_mib=120 * 1024,
                accelerators=hardware._accelerators(["Test GPU, 593.1, [N/A]", "Test NPU, 593.1, 65536"]),
                tools=["git", "ffmpeg"], observed=int(time.time())) | overrides


def pair(profile=None, tags=("build",), **spec):
    token = secrets.token_hex(32)
    if profile:
        spec["hardware"] = profile
    d = relay.dispatch("enroll", token, dict(name="lab", project="demo", capabilities=list(tags), spec=spec))
    team.approve(d["id"], d["code"])
    assert team.exchange(token, "poll")["state"] == "idle"
    return token, d["id"]


def test_private_inspection_without_driver_or_network(fo_home, monkeypatch, capsys):
    def unavailable():
        raise OSError()
    monkeypatch.setattr(hardware, "_nvidia", unavailable)
    monkeypatch.setattr(hardware.shutil, "which", lambda t: "/private/bin/git" if t == "git" else None)
    monkeypatch.setattr(hardware.platform, "machine", lambda: "aarch64")
    monkeypatch.setattr(hardware.platform, "system", lambda: "Linux")
    main(["hardware", "inspect"])
    raw = capsys.readouterr().out
    h = json.loads(raw)
    assert h["accelerators"] is None and h["arch"] == "arm64" and h["tools"] == ["git"]
    assert "/private/" not in raw and not (fo_home / "ledger.sqlite").exists()


@pytest.mark.parametrize("bad", [
    {"secret": "private"}, {"arch": "unsafe"}, {"threads": True}, {"ram_mib": -1}, {"tools": ["git", "git"]},
    {"observed": 2**39}, {"tools": ["git --version"]}, {"accelerators": [{"kind": "gpu", "path": "no"}]},
])
def test_bad_pairing_reports_rejected(fo_home, bad):
    with pytest.raises(ValueError):
        team.enroll("test", "demo", ["probe"], secrets.token_hex(32), {"hardware": report(**bad)})


def test_join_hardware_is_opt_in(setup, monkeypatch):
    ledger.kv_set("worker_endpoint", json.dumps(dict(url="https://127.0.0.1:3333", pin="b"*64)))
    assert "--share-hardware" not in fleet.onboard("demo", "probe")["command"]
    assert "--share-hardware" in fleet.onboard("demo", "probe", share_hardware=True)["command"]
    calls = []
    monkeypatch.setattr(hardware, "inspect_host", lambda: calls.append(True) or report())
    monkeypatch.setattr(relay, "call", lambda p, op, **kw: relay.dispatch(op, p["token"], kw))
    args = ["join", "--url", "https://127.0.0.1:3333", "--pin", "b"*64, "--project", "demo", "--enroll-only"]
    main(args)
    assert not calls and "hardware" not in team.snapshot()["devices"][0]["spec"]
    main(args + ["--profile", "shared", "--share-hardware"])
    assert len(calls) == 1 and any("hardware" in d["spec"] for d in team.snapshot()["devices"])
    assert not team.hardware_plan("demo", "probe")["devices"]  # both still pending


def test_only_approved_adapters_and_real_gpus(setup):
    token, dev = pair(report(), models=["a"])
    pair(report(system="windows"))
    pair(report(), tags=("probe",))
    pair()
    need = dict(system="linux", arch="arm64", threads=16, tool="ffmpeg", gpus=1, ram_gb=96)
    plan = mcp_server.hardware_plan("demo", "build", **need)
    assert plan["advisory"] and plan["recommended"] == dev
    assert {r["reason"] for r in plan["devices"]} == {
        "eligible", "OS mismatch or unknown", "hardware unknown", "capability not approved"}
    assert token not in json.dumps(plan)
    assert not team.snapshot()["requests"]
    for key, bad in dict(arch="x86_64", tool="blender", gpus=2, threads=21, ram_gb=121, model="b").items():
        assert not team.hardware_plan("demo", "build", **(need | {key: bad}))["recommended"]
    assert not team.hardware_plan("demo", "ffmpeg")["recommended"]
    with pytest.raises(ValueError, match="tool"):
        team.draft("demo", "build", "job", "criteria", target=dev, requirements={"tool": "blender"})


def test_legacy_capacity_and_explicit_ceilings():
    need = dict(gpus=2, ram_gb=30)
    assert not hardware.mismatch(fleet.spec(**need), need)
    assert hardware.mismatch(dict(hardware=report(), **need), need)
    assert hardware.mismatch(dict(hardware=report(), ram_gb=8), {"ram_gb": 9})
    assert hardware.mismatch(dict(hardware=report(accelerators=None)), {"gpus": 1})
    assert not hardware.mismatch({}, {})
    assert set(fleet.requirements()) == {"pool", "units", "gpus", "ram_gb", "model", "return_mb", "asset"}


def test_matching_at_poll_and_recheck_before_launch(setup, tmp_path):
    a, dev = pair(report())
    b, _ = pair(report(arch="x86_64"))
    c, _ = pair()
    args = ["demo", "build", "test", "prove", "stable"]
    rid = mcp_server.draft_handoff(*args, arch="arm64", tool="ffmpeg")["id"]
    assert mcp_server.draft_handoff(*args, arch="arm64", tool="ffmpeg")["id"] == rid
    with pytest.raises(ValueError, match="key"):
        mcp_server.draft_handoff(*args, arch="arm64", tool="git")
    team.decide(rid, "release")
    for peer in [b, c]:
        assert team.exchange(peer, "poll")["state"] == "idle"
    claim = team.exchange(a, "poll")
    assert claim["task"]["id"] == rid
    assert not team.hardware_plan("demo", "build", arch="arm64")["recommended"]
    hardware.forget(dev)
    assert team.exchange(a, "launch", turn=claim["turn"], lease=claim["lease"])["state"] == "paused"
    assert team.read(rid)["state"] == "queued"
    assert team.exchange(a, "poll")["state"] == "idle"
    file = tmp_path / "report.json"
    file.write_text(json.dumps(report()))
    hardware.bind(dev, file)
    assert team.exchange(a, "poll")["state"] == "reserved"


def test_exclusions_and_read_only_preview(setup):
    _, old = pair(report(observed=int(time.time()) - 365 * 86400))
    _, offline = pair(report())
    with ledger.db(write=True) as db:
        db.execute("update devices set last_seen=null where id=?", (offline,))
    plan = team.hardware_plan("demo", "build", tool="git")
    assert plan["recommended"] == old
    assert {r["id"]: r["reason"] for r in plan["devices"]} == {
        old: "eligible", offline: "offline"}
    coordinator.pause(True)
    assert not team.hardware_plan("demo", "build")["recommended"]
    assert not coordinator.snapshot()["jobs"]


def test_old_snapshot_can_be_bound_and_used_through_launch(setup, tmp_path):
    token, dev = pair()
    bid = board()
    ready(bid, "Lab")
    saved = report(observed=int(time.time()) - 5 * 365 * 86400)
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(saved))
    hardware.bind(dev, path, "Lab")
    need = dict(tool="ffmpeg", system="linux", arch="arm64", gpus=1, threads=16, ram_gb=96)
    plan = mcp_server.hardware_plan("demo", "build", **need)
    assert plan["recommended"] == dev
    spec = plan["devices"][0]["spec"]
    assert spec["hardware_fresh"] and spec["hardware"] == saved
    with ledger.db(write=True) as db:
        db.execute("update gpu_stations set measured=0")
    station = gpu.plan(bid)["stations"][0]
    assert station["hardware_fresh"] and station["hardware"] == saved
    assert station["reason"] == "needs benchmark"
    rid = team.draft("demo", "build", "build", "verify", target=dev, requirements=need)
    team.decide(rid, "release")
    claim = team.exchange(token, "poll")
    assert claim["task"]["id"] == rid
    ref = dict(turn=claim["turn"], lease=claim["lease"])
    assert team.exchange(token, "launch", **ref)["state"] == "running"


def test_matching_history_and_pool_limits(setup):
    fleet.set_pool("lab", 1, reserved=1)
    a, dev = pair(report(), pool="lab")
    pair(report(), pool="lab")
    req = dict(pool="lab", units=1, tool="git")
    assert not team.hardware_plan("demo", "build", **req)["recommended"]
    fleet.set_pool("lab", 1)
    rid = team.draft("demo", "build", "test", "prove", target=dev, requirements=req)
    team.decide(rid, "release")
    c = team.exchange(a, "poll")
    ref = dict(turn=c["turn"], lease=c["lease"])
    team.exchange(a, "launch", **ref)
    team.exchange(a, "finish", **ref, report={"outcome": "done", "evidence": "results"})
    team.decide(rid, "accept")
    assert team.hardware_plan("demo", "build", **req)["recommended"] == dev


def test_owner_link_does_not_grant_a_replay(setup, tmp_path):
    _, dev = pair()
    _, other = pair()
    bid = board()
    session = ready(bid, "Lab", "noca", p95=21000)
    file = tmp_path / "report.json"
    file.write_text(json.dumps(report()))
    main(["hardware", "bind", dev, str(file), "--station", "lab"])
    with pytest.raises(ValueError):
        hardware.bind(other, file, "Lab")
    assert not gpu.plan(bid, 60)["selected"]
    assert gpu.plan(bid, 30)["stations"][0]["paired_device"] == dev
    assert dashboard.state()["gpus"][0]["hardware"]["system"] == "linux"
    gpu.disconnect("Lab", session)
    assert not gpu.plan(bid, 30)["selected"]
    assert team.hardware_plan("demo", "build", tool="git")["recommended"] == dev
    gpu.manage("Lab", "forget")
    assert not next(d for d in team.snapshot()["devices"] if d["id"] == dev)["spec"]["station"]
    team.revoke(dev)
    with pytest.raises(ValueError):
        hardware.bind(dev, file)
    assert not team.hardware_plan("demo", "build", tool="git")["recommended"]


def test_owner_can_share_physical_facts_without_cross_project_handoffs(setup, tmp_path):
    projects = config.load_projects()
    projects["other"] = config.Project("other", tmp_path, isolation="none")
    config.save_projects(projects)
    bid = board()
    ready(bid, "Station", "noca", p95=21000)
    token = secrets.token_hex(32)
    d = team.enroll("peer", "other", ["hermes"], token, {"models": ["private-model"]})
    team.approve(d["id"], d["code"])
    file = tmp_path / "hardware.json"
    file.write_text(json.dumps(report()))
    hardware.bind(d["id"], file, "Station")
    p = gpu.plan(bid, 30, "noca")
    assert p["selected"] == "Station" and p["stations"][0]["hardware"]["threads"] == 20
    assert p["stations"][0]["paired_device"] is None and "private-model" not in json.dumps(p)
    assert not team.hardware_plan("demo", "hermes")["devices"]
    with pytest.raises(ValueError, match="project"):
        team.draft("demo", "hermes", "check", "criteria", target=d["id"])
    rid = team.draft("demo", "hermes", "check", "criteria", requirements={"tool": "git"})
    team.decide(rid, "release")
    assert team.exchange(token, "poll")["state"] == "idle"


def test_local_cli_rules_explicit_and_execution_check(fo_home, monkeypatch):
    write_config(fo_home, {"native": dict(type="cli", preset="codex", requires={"system": "linux", "tool": "git"}),
                           "other": dict(type="cli", preset="codex", requires={"system": "windows"})},
                 [dict(when={"kind": "code"}, pattern="cascade", workers=["other", "native"])])
    monkeypatch.setattr(hardware, "inspect_host", lambda **_: report())
    cfg = config.load()
    plan = orchestrator.make_plan(cfg, "build this", None)
    assert plan.workers == ["native"] and "OS" in plan.skipped["other"]
    with pytest.raises(RuntimeError, match="OS"):
        orchestrator.make_plan(cfg, "build this", None, workers=["other"])
    coordinator.fingerprint(cfg, None, ["native"])
    monkeypatch.setattr(hardware, "inspect_host", lambda **_: report(tools=[]))
    with pytest.raises(ValueError, match="tool"):
        coordinator.fingerprint(cfg, None, ["native"])
    with pytest.raises(ValueError):
        config._worker("cloud", dict(type="api", model="fake", provider="local", requires={"threads": 8}))
    with pytest.raises(ValueError):
        config._worker("local", dict(type="cli", preset="codex", requires={"tool": "any-command"}))


def test_planner_gets_eligible_workers_without_raw_inventory(fo_home, monkeypatch):
    from fusionopen.adapters import api_model
    write_config(fo_home, {"planner": dict(type="api", provider="local", model="fake"),
                           "suitable": dict(type="cli", preset="codex", requires={"system": "linux"}),
                           "unsuitable": dict(type="cli", preset="codex", requires={"arch": "x86_64"})},
                 extra={"orchestrator": {"kind": "model", "model": "planner"}})
    monkeypatch.setattr(hardware, "inspect_host", lambda **_: report())

    def model(cfg, worker, prompt, **kw):
        assert "Test GPU" not in prompt and "unsuitable" not in prompt and "suitable" in prompt
        return SimpleNamespace(ok=True, output=json.dumps(dict(
            kind="code", pattern="cascade", workers=["unsuitable", "suitable"])))
    monkeypatch.setattr(api_model, "complete", model)
    plan = orchestrator.make_plan(config.load(), "build", None)
    assert plan.workers == ["suitable"] and plan.orchestrator == "model:planner"
    assert "architecture" in plan.skipped["unsuitable"]
