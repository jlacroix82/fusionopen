"""Owner and remote worker boundaries, retries, recovery, memory and local execution."""
import hashlib
import json
import secrets
import shutil
import ssl
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import yaml

from fusionopen import config, coordinator, dashboard, ledger, relay, runner, team, worktree


@pytest.fixture
def setup(fo_home, repo):
    projects = {"game": config.Project("game", repo, test="git status --short"),
                "lab": config.Project("lab", repo, isolation="none")}
    config.save_projects(projects)
    return projects["game"]


def device(project="game", tags=("art",), name="lab"):
    token = secrets.token_hex(32)
    result = team.enroll(name, project, list(tags), token)
    team.approve(result["id"], result["code"])
    return token, result["id"]


def queue(tag="art", **kwargs):
    rid = team.draft("game", tag, "produce", "evidence", **kwargs)
    team.decide(rid, "release")
    return rid


def launch(token):
    claim = team.exchange(token, "poll")
    assert claim["state"] == "reserved"
    ref = {k: claim[k] for k in ("turn", "lease")}
    assert team.exchange(token, "launch", **ref)["state"] == "running"
    return claim["task"], ref


def finish(token, ref, **report):
    assert team.exchange(token, "finish", **ref, report=report)["state"] == "received"


def age():
    with ledger.db(write=True) as db:
        db.execute("update remote_turns set seen=0")


def test_pair_is_one_use_redacted_scoped_and_expires(setup):
    token = "a" * 64
    d = team.enroll("pc", "game", ["check"], token)
    assert team.exchange(token, "poll") == {"state": "pending"}
    assert token not in json.dumps(dashboard.state())
    assert d["code"] not in json.dumps(dashboard.state())
    with pytest.raises(ValueError):
        team.approve(d["id"], "bad")
    team.approve(d["id"], d["code"])
    with pytest.raises(ValueError):
        team.approve(d["id"], d["code"])
    for tag in ("art", "probe"):
        with pytest.raises(ValueError):
            queue(tag, target=d["id"])
    with pytest.raises(ValueError):
        team.draft("lab", "check", "x", "y", target=d["id"])
    team.revoke(d["id"])
    with pytest.raises(PermissionError):
        team.exchange(token, "poll")
    d = team.enroll("pc", "lab", ["probe"], "b" * 64)
    with ledger.db(write=True) as db:
        db.execute("update devices set created=0")
        assert not db.execute("select 1 from devices where secret_hash=?", (token,)).fetchone()
    with pytest.raises(ValueError):
        team.approve(d["id"], d["code"])
    with pytest.raises(PermissionError):
        team.exchange("b" * 64, "poll")


def test_release_atomic_project_capability_and_lease(setup):
    a, _ = device()
    b, _ = device()
    c, _ = device("lab")
    d, _ = device(tags=("check",))
    rid = team.draft("game", "art", "produce", "evidence", request_key="same")
    assert team.exchange(a, "poll")["state"] == "idle"
    team.decide(rid, "release")
    assert team.draft("game", "art", "produce", "evidence", request_key="same") == rid
    with pytest.raises(ValueError):
        team.draft("game", "art", "changed", "evidence", request_key="same")
    for token in c, d:
        assert team.exchange(token, "poll")["state"] == "idle"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda t: team.exchange(t, "poll"), (a, b)))
    if results[1]["state"] == "reserved":
        results.reverse()
        a, b = b, a
    assert [r["state"] for r in results] == ["reserved", "idle"]
    ref = {k: results[0][k] for k in ("turn", "lease")}
    assert results[0]["task"]["revision"] == worktree.revision(setup)
    assert results[0]["task"]["memory"] is None
    assert team.exchange(a, "poll")["state"] == "busy"
    with pytest.raises(PermissionError):
        team.exchange(b, "launch", **ref)
    with pytest.raises(PermissionError):
        team.exchange(a, "launch", turn=ref["turn"], lease="fake")
    with pytest.raises(ValueError):
        finish(a, ref, outcome="done", evidence="too early")
    coordinator.pause(True)
    assert team.exchange(a, "launch", **ref)["state"] == "paused"
    assert team.exchange(b, "poll")["state"] == "paused"
    coordinator.pause(False)
    task, ref = launch(b)
    assert task["id"] == rid
    assert team.exchange(b, "pulse", **ref)["state"] == "running"
    with pytest.raises(ValueError):
        team.exchange(b, "launch", **ref)
    for _ in range(2):
        finish(b, ref, outcome="done", evidence="result")
    assert team.exchange(b, "finish", **ref, report={"outcome": "failed"})["state"] == "expired"
    assert team.read(rid)["state"] == "review"
    assert ref["lease"] not in json.dumps(team.read(rid))
    team.decide(rid, "accept")
    assert team.read(rid)["state"] == "complete"


@pytest.mark.parametrize("revoke", [False, True])
def test_before_launch_reclaim_after_launch_confirm(setup, revoke):
    a, aid = device()
    b, bid = device()
    c, _ = device()
    rid = queue()
    old = team.exchange(a, "poll")
    team.revoke(aid) if revoke else age()
    assert team.read(rid)["state"] == "queued"
    if not revoke:
        assert team.exchange(a, "launch", turn=old["turn"], lease=old["lease"])["state"] == "expired"
    _, ref = launch(b)
    team.revoke(bid) if revoke else age()
    assert team.exchange(c, "poll")["state"] == "idle"
    assert team.read(rid)["state"] == "uncertain"
    team.decide(rid, "confirm-retry")
    _, fresh = launch(c)
    if revoke:
        with pytest.raises(PermissionError):
            finish(b, ref, outcome="done", evidence="late")
    else:
        assert team.exchange(b, "pulse", **ref)["state"] == "expired"
    finish(c, fresh, outcome="failed", evidence="failed check")
    assert [t["state"] for t in team.read(rid)["turns"]] == ["expired", "uncertain", "failed"]
    assert team.read(rid)["state"] == "held"


def test_agent_questions_and_reviewed_child_resume_original(setup):
    a, _ = device()
    b, _ = device(tags=("art", "inspect"))
    rid = queue()
    _, ref = launch(a)
    finish(a, ref, outcome="needs_input", question="format?")
    team.decide(rid, "answer", "png")
    assert team.exchange(b, "poll")["state"] == "idle"
    task, ref = launch(a)
    assert task["answer"] == "png" and task["id"] == rid
    for _ in range(2):
        finish(a, ref, outcome="handoff", capability="inspect", need="review", criteria="feedback")
    assert team.read(rid)["state"] == "waiting"
    child, = [r for r in team.snapshot()["requests"] if r["parent"] == rid]
    assert child["state"] == "draft"
    assert team.exchange(b, "poll")["state"] == "idle"
    team.decide(child["id"], "release")
    item, ref = launch(b)
    assert item["revision"] == task["revision"] and item["depth"] == 1
    finish(b, ref, outcome="done", evidence="looks good")
    assert team.exchange(a, "poll")["state"] == "idle"
    team.decide(child["id"], "accept")
    assert team.exchange(b, "poll")["state"] == "idle"
    resumed, ref = launch(a)
    assert resumed["id"] == rid and resumed["answer"] == "looks good"
    finish(a, ref, outcome="done", evidence="ready")
    seq = team.events("game")[-1]["seq"]
    team.decide(rid, "accept")
    assert [e["kind"] for e in team.events("game", seq)] == ["handoff.complete"]
    assert not team.events("lab")


def test_published_memory_is_project_scoped_and_opt_in(setup):
    a, _ = device()
    note = team.remember("game", "use atlas", "run 42", "32px", proposal=True)
    other = team.remember("lab", "private", "run 45")
    assert not team.brief("game")["notes"]
    rid = team.draft("game", "art", "need", "criteria")
    for nid in note, other:
        with pytest.raises(ValueError):
            team.decide(rid, "release", note_id=nid)
    team.decide_note(note, True)
    assert team.brief("game", "32PX")["notes"][0]["summary"] == "use atlas"
    assert not team.brief("lab", "32px")["notes"]
    team.decide(rid, "release", note_id=note)
    task, _ = launch(a)
    assert task["memory"]["source"] == "run 42"
    assert "private" not in json.dumps(task)


def test_local_checks_adapter_and_scope(setup, fo_home):
    task = dict(project="game", capability="check", revision="0000000", need="untrusted")
    profile = dict(project="game", capabilities=["check", "art"])
    assert runner.perform(profile, task, "turn")["outcome"] == "failed"
    task["revision"] = worktree.revision(setup)
    assert runner.perform(profile, task, "turn")["outcome"] == "done"
    task["capability"] = "art"
    with pytest.raises(ValueError):
        runner.perform(profile, task, "turn")
    adapter = [sys.executable, "-c", "import sys,json; print(json.dumps(dict(outcome='done', "
               "evidence=json.load(sys.stdin)['need'])))"]
    (fo_home / "runner.yaml").write_text(yaml.safe_dump({"game": {"art": adapter}}))
    assert runner.perform(profile, task, "turn")["evidence"] == "untrusted"
    task["project"] = "lab"
    with pytest.raises(ValueError):
        runner.perform(profile, task, "turn")


def test_remote_interface_denies_owner_routes_and_extra_fields(setup):
    for op in ("approve", "release", "team", "api/state", "revoke"):
        with pytest.raises(ValueError):
            relay.dispatch(op, "untrusted", {})
    with pytest.raises(ValueError):
        relay.dispatch("poll", "untrusted", {"command": "invalid"})


@pytest.mark.skipif(not shutil.which("openssl"), reason="requires openssl for ephemeral certificate")
def test_real_pinned_https_worker(setup, tmp_path, capsys):
    cert, key = tmp_path / "cert", tmp_path / "key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost"],
                   check=True, capture_output=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    with relay.Relay(("127.0.0.1", 0), relay.WorkerHandler) as server:
        server.context = ctx
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            args = SimpleNamespace(url=f"https://127.0.0.1:{server.server_port}", pin="0"*64,
                                   profile="test", offer="probe", project="game", name="pc", enroll_only=True)
            with pytest.raises(PermissionError):
                runner.join(args)
            assert not team.snapshot()["devices"]
            args.pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
            runner.join(args)
            profile = json.loads(runner._path("test").read_text())
            message = capsys.readouterr().out
            assert profile["token"] not in message
            team.approve(profile["id"], message.split("code ")[1].split()[0])
            rid = queue("probe", target=profile["id"])
            assert runner.once(profile) == "received"
            assert team.read(rid)["state"] == "review"
            assert team.snapshot()["devices"][0]["verified"]
            team.revoke(profile["id"])
            with pytest.raises(PermissionError):
                runner.once(profile)
        finally:
            server.shutdown()
            thread.join()


def test_reroute_requires_fresh_release_and_drops_private_answers(setup):
    a, did = device()
    b, _ = device()
    note = team.remember("game", "private", "log")
    params = dict(project="game", capability="art", need="need", criteria="done",
                  target=did, request_key="safe-retry")
    rid = team.draft(**params)
    team.decide(rid, "release", note_id=note)
    task, ref = launch(a)
    assert task["memory"]["summary"] == "private"
    finish(a, ref, outcome="needs_input", question="which color?")
    team.decide(rid, "answer", "blue")
    team.revoke(did)
    team.decide(rid, "confirm-reroute")
    assert team.draft(**params) == rid
    assert team.exchange(b, "poll")["state"] == "idle"
    team.decide(rid, "release")
    task, _ = launch(b)
    assert task["memory"] is task["question"] is task["answer"] is None


def test_limits_invalid_receipts_and_pause(setup, monkeypatch):
    a, _ = device(tags=("probe",))
    rid = queue("probe")
    task, ref = launch(a)
    with pytest.raises(ValueError):
        finish(a, ref, outcome="done", evidence="bad receipt")
    monkeypatch.setattr(team, "MAX_DEPTH", 0)
    with pytest.raises(ValueError):
        finish(a, ref, outcome="handoff", capability="probe", need="more", criteria="proof")
    finish(a, ref, outcome="needs_input", question="continue?")
    monkeypatch.setattr(team, "MAX_TURNS", 1)
    team.decide(rid, "answer", "go")
    assert team.exchange(a, "poll")["state"] == "idle"
    assert team.read(rid)["state"] == "held"


def test_additive_ledger_upgrade_keeps_local_reviews(setup):
    rid = ledger.new_run("game", "first", "standard", "single", "rules")
    ledger.update_run(rid, status="ready")
    with ledger.db(write=True) as db:
        for table in ("team_events", "remote_turns", "handoffs", "devices", "project_notes"):
            db.execute("drop table " + table)
    assert team.snapshot()["requests"] == []
    assert ledger.inbox()[0]["id"] == rid
