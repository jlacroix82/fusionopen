"""0.4 cross-machine, owner boundary, upgrade, scheduler and reporting tests."""
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time

import pytest

from fusionopen import (artifacts, briefing, config, coordinator, fleet, ledger,
                        peer, relay, runner, team, worktree)


@pytest.fixture
def project(fo_home, repo):
    p = config.Project("game", repo, test="git status --short")
    config.save_projects({"game": p})
    return p


def worker(tag="sync-check", **kwargs):
    profile = dict(project="game", capabilities=[tag], token=secrets.token_hex(32), spec=fleet.spec(**kwargs))
    result = team.enroll(name="test", **profile)
    team.approve(result["id"], result["code"])
    return profile


def draft(tag="sync-check", **kwargs):
    return team.draft("game", tag, "Run checks", "Proof at commit", **kwargs)


def connect(monkeypatch):
    def call(profile, op, **payload):
        return relay.dispatch(op, profile["token"], payload)
    monkeypatch.setattr(relay, "call", call)


def test_sync_ready_branch_returns_verified_build_without_touching_head(project, fo_home, monkeypatch, tmp_path):
    connect(monkeypatch)
    def git(*args):
        return worktree._git(project.path, *args)
    base = worktree.revision(project)
    git("checkout", "-qb", "fo/candidate")
    (project.path / "app.txt").write_text("pending")
    git("commit", "-am", "pending")
    rev = worktree.revision(project)
    git("checkout", "main")
    (project.path / "private.txt").write_text("untracked")
    command = tmp_path / "build.py"
    command.write_text("""from pathlib import Path
import os,subprocess
assert Path("app.txt").read_text()=="pending" and not Path("private.txt").exists()
assert subprocess.check_output(["git","rev-parse","HEAD"]).decode().strip()==os.environ["FO_REVISION"]
assert subprocess.check_output(["git","rev-list","--count","HEAD"]).strip()==b"1"
Path(os.environ['FO_OUTPUT']).write_bytes(Path(os.environ['FO_ASSET']).read_bytes()[::-1])
""")
    project.test = f'"{sys.executable}" "{command}"'
    config.save_projects({"game": project})
    profile = worker()
    rid = ledger.new_run("game", "pending", "standard", "single", "rules")
    ledger.update_run(rid, status="ready", branch="fo/candidate")
    asset = tmp_path / "input.asset"
    content = secrets.token_bytes(artifacts.CHUNK + 10)
    asset.write_bytes(content)
    aid = artifacts.add("game", asset)
    handoff = draft(run_id=rid, requirements={"asset": aid, "return_mb": 1})
    assert team.read(handoff)["revision"] == rev
    team.decide(handoff, "release")
    assert runner.once(profile) == "received"
    r = team.read(handoff)
    assert r["state"] == "review", r["evidence"]
    out, = [f for f in r["files"] if f["kind"] == "build"]
    assert out["revision"] == rev and out["digest"] == hashlib.sha256(content[::-1]).hexdigest()
    artifacts.export(out["id"], tmp_path/"out")
    assert (tmp_path/"out").read_bytes() == content[::-1]
    assert worktree.revision(project) == base and (project.path / "app.txt").read_text().strip() == "hello"
    assert ledger.get_run(rid)["status"] == "ready"


def test_artifact_migration_integrity_and_missing_volume(project, tmp_path):
    src = tmp_path/"checkpoint"
    src.write_bytes(b"content")
    aid = artifacts.add("game", src, "checkpoint")
    dst = tmp_path/"nas"
    dst.mkdir()
    assert artifacts.migrate(dst)["verified"] == 1
    assert artifacts.export(aid)["size"] == 7
    with pytest.raises(FileExistsError):
        artifacts.export(aid, src)
    obj = artifacts._blob(dst, artifacts.export(aid)["digest"])
    obj.write_bytes(b"changed")
    with pytest.raises(ValueError):
        artifacts.export(aid)
    (dst/artifacts.MARKER).unlink()
    assert not artifacts.status()["online"]
    with pytest.raises(ValueError):
        artifacts.add("game", src)


def test_transfer_scope_and_size(project, tmp_path):
    p = worker()
    other = artifacts.add("game", project.path/"app.txt")
    rid = draft(requirements={"return_mb": 1})
    team.decide(rid, "release")
    token = p["token"]
    a = team.exchange(token, "poll")
    ref = {k:a[k] for k in ("turn","lease")}
    with pytest.raises(ValueError):
        team.exchange(token, "chunk", **ref, aid=other, offset=0)
    team.exchange(token, "launch", **ref)
    with pytest.raises(ValueError, match="verified result"):
        team.exchange(token, "finish", **ref, report={"outcome": "done", "evidence": a["task"]["revision"]})
    with pytest.raises(PermissionError):
        team.exchange(token, "chunk", **ref, aid=other, offset=0)
    with pytest.raises(ValueError):
        team.exchange(token, "upload", **ref, name="../file", data="YQ==", digest="a"*64, offset=0)
    with pytest.raises(ValueError):
        team.exchange(token, "upload", **ref, name="file", data="YQ==", digest="a"*64, offset=1024**2)
    did = team.snapshot()["devices"][0]["id"]
    team.revoke(did)
    with pytest.raises(PermissionError):
        team.exchange(token, "chunk", **ref, aid=a["task"]["files"]["source"]["id"], offset=0)


def test_pool_capacity_model_hardware_and_uncertain_holds(project):
    req = dict(pool="spark", units=8, gpus=8, ram_gb=512, model="m")
    fleet.set_pool("spark", 8, reserved=8)
    a, b = [worker("review", pool="spark", gpus=8, ram_gb=900, models=["m"])["token"] for _ in range(2)]
    c = worker("review", pool="spark", gpus=1, ram_gb=32, models=["x"])["token"]
    one, two = [draft("review", requirements=req) for _ in range(2)]
    for rid in (one, two):
        team.decide(rid, "release")
    assert team.exchange(a, "poll")["state"] == "idle"
    assert team.snapshot()["requests"][0]["waiting_for"] == "pool capacity"
    fleet.set_pool("spark", 8)
    assert team.exchange(c, "poll")["state"] == "idle"
    claim = team.exchange(a, "poll")
    assert claim["state"] == "reserved"
    assert team.exchange(b, "poll")["state"] == "idle"
    team.exchange(a, "launch", turn=claim["turn"], lease=claim["lease"])
    with ledger.db(write=True) as db:
        db.execute("update remote_turns set seen=0")
    assert team.exchange(b, "poll")["state"] == "idle"
    with pytest.raises(ValueError):
        fleet.set_pool("spark", 8, reserved=1)
    team.decide(claim["task"]["id"], "decline")
    assert team.exchange(b, "poll")["state"] == "reserved"


def test_onboarding_and_native_hermes_role(project, monkeypatch):
    assert fleet.onboard()["projects"] == ["game"]
    assert "hermes" in fleet.onboard("game")["roles"]
    ledger.kv_set("worker_endpoint", json.dumps(dict(url="https://127.0.0.1:1234", pin="d"*64)))
    invite = fleet.onboard("game", "hermes", model="local")
    assert "--model local" in invite["command"] and "token" not in invite["command"]
    connect(monkeypatch)
    profile = worker("hermes", models=["local"])
    rid = draft("hermes", requirements={"model": "local"})
    team.decide(rid, "release")
    monkeypatch.setattr(peer.shutil, "which", lambda name: "/fake/hermes")
    def hermes(args, **kwargs):
        assert "--query-file" in args and "Run checks" not in args
        assert args[args.index("--toolsets")+1] == "todo" and "local" in args
        assert profile["token"].encode() not in kwargs["input"] and b"Run checks" in kwargs["input"]
        return subprocess.CompletedProcess(args, 0, stdout=b"QUESTION: Which platform?")
    monkeypatch.setattr(peer.subprocess, "run", hermes)
    assert runner.once(profile) == "received"
    assert team.read(rid)["question"] == "Which platform?"


def test_daily_once_and_unknown_costs(project, monkeypatch):
    now = time.time()
    # Keep the recorded completion inside the first snapshot even on slow CI disks.
    monkeypatch.setattr(ledger.time, "time", lambda: now)
    monkeypatch.setattr(briefing.time, "localtime", lambda ts: time.struct_time((2026,12,14,7,5,0,0,0,0)))
    rid = ledger.new_run("game", "task", "standard", "single", "local")
    ledger.update_run(rid, status="ready", finished=now)
    ledger.add_attempt(rid, "lead", "draft", True, False, None, "private output", now-10)
    briefing.daily(now+1)
    briefing.daily(now+10)
    latest = briefing.latest()["report"]
    assert latest["through"] == now+1 and latest["estimated_usd"] is None
    assert latest["unpriced_attempts"] == 1 and latest["review"][0]["id"] == rid
    assert "private output" not in str(latest)
    cfg = config.load()
    cfg.raw["cost_per_attempt_usd"] = {"lead": 0.10}
    monkeypatch.setattr(config, "load", lambda: cfg)
    assert briefing.report(now=now+10)["estimated_usd"] == .10
