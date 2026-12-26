import csv
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from fusionopen import artifacts, cluster, continuity, coordinator, engine, ledger, mcp_server, studio, swarm, team
from fusionopen.adapters.base import Result
from fusionopen.cli import main
from .conftest import write_config
from .test_studio import board, setup


@pytest.fixture
def ready(setup, fo_home, repo, monkeypatch):
    import yaml
    path = fo_home / "config.yaml"
    cfg = yaml.safe_load(path.read_text())
    cfg["workers"]["reader"] = dict(type="api", model="local-test", provider="mock", pool="gpu")
    write_config(fo_home, cfg["workers"], extra={"providers": {**cfg["providers"], "mock": dict(kind="loopback", base_url="http://127.0.0.1")}})
    cluster.configure("gpu", 4, 3, 3, interactive=1)
    bid = board()
    item = studio.add(bid, "Improve readability", ["app.txt"])
    original = engine.run_worker
    payloads = []

    def run(cfg, worker, prompt, workdir, readonly=False):
        if worker.name != "reader":
            return original(cfg, worker, prompt, workdir, readonly=readonly)
        assert workdir is None and readonly
        payloads.append(prompt)
        stats = dict(prompt_tokens=100, completion_tokens=20, total_tokens=120,
                     prompt_tokens_details=dict(cached_tokens=75))
        return Result("reader", True, "proposal " + str(len(payloads)), meta={"usage": stats})

    monkeypatch.setattr(engine, "run_worker", run)
    return bid, item, payloads


def test_draft_and_backpressure(ready, repo, setup):
    bid, item, prompts = ready
    main(["studio", "prepare", bid, "reader"])
    assert not coordinator.claim() and not prompts
    assert studio.report(bid)["swarm"]["groups"] == 1
    with pytest.raises(ValueError):
        studio.start(bid)
    main(["studio", "launch", bid])
    with pytest.raises(ValueError):
        swarm.launch(bid)
    with ThreadPoolExecutor(max_workers=5) as pool:
        claims = [job for job in pool.map(lambda _: coordinator.claim(), range(5)) if job]
    assert len({j["id"] for j in claims}) == 2
    for job in claims:
        assert coordinator.perform(job).status == "answered"
    swarm.pause(bid)
    assert coordinator.claim() is None
    swarm.launch(bid)
    while job := coordinator.claim():
        coordinator.perform(job)
    assert len(prompts) == 4
    assert len({p.rsplit("\n", 1)[0] for p in prompts}) == 1
    s = studio.report(bid)["swarm"]
    assert (s["answers"], s["state"], s["cached_tokens"], s["output_tokens"]) == (4, "review", 300, 80)
    assert not studio.report(bid)["jobs"] and studio.report(bid)["state"] == "draft"
    assert (repo / "app.txt").read_text() == "hello\n"
    picked = s["briefs"][0]
    swarm.select(bid, picked["slot"])
    assert swarm.advice(bid, item) == [picked["answer"]]
    studio.start(bid)
    assert coordinator.perform(coordinator.claim()).status == "candidate"
    assert picked["answer"] in setup[1][-1][1]
    assert all(x["answer"] not in setup[1][-1][1] for x in s["briefs"][1:])
    assert coordinator.perform(coordinator.claim()).status == "integrated"
    assert continuity.lesson(bid, picked["job"], "Measure the result").startswith("note-")
    assert not team.brief("demo")["notes"]


def test_full_round_import_with_no_inference(ready, tmp_path):
    bid, item, prompts = ready
    file = tmp_path / "tasks.csv"
    rev = studio.report(bid)["head"]

    def build(count, revision=rev):
        with file.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["board", "revision", "studio_item", "subject", "role", "assignment"])
            for n in range(count):
                writer.writerow([bid, revision, item, f"subject {n//4}", str(n % 4), "Check"])

    build(128)
    assert swarm.prepare(bid, "reader", file)["proposals"] == 128
    for n, r in ((129, rev), (1, "bad")):
        build(n, r)
        with pytest.raises(ValueError):
            swarm.prepare(bid, "reader", file)
    assert not coordinator.snapshot()["jobs"]
    overview = mcp_server.studio_board(bid)["swarm"]
    assert overview["planned"] == 128 and "briefs" not in overview
    assert mcp_server.studio_proposals(bid, item=item)["next_slot"] == 8
    assert mcp_server.studio_proposals(bid, after_slot=124)["next_slot"] is None
    cluster.configure("gpu", 128, 128, 128, interactive=0)
    swarm.launch(bid)
    coordinator.pause(True)
    assert not coordinator.claim()
    coordinator.pause(False)
    jobs = [coordinator.claim() for _ in range(128)]
    assert len({j["id"] for j in jobs}) == 128 and not coordinator.claim()
    assert not prompts
    with pytest.raises(ValueError):
        swarm.close(bid)


def test_late_or_retired_worker_cannot_replay(ready):
    bid, _, _ = ready
    swarm.prepare(bid, "reader")
    swarm.launch(bid)
    claim = coordinator.claim()
    with ledger.db(write=True) as con:
        con.execute("update swarms set deadline=?", (time.time()-1,))
        con.execute("update jobs set heartbeat=1 where id=?", (claim["id"],))
    assert not coordinator.claim()
    assert studio.report(bid)["swarm"]["state"] == "paused"
    with pytest.raises(ValueError):
        swarm.launch(bid)
    with pytest.raises(ValueError):
        swarm.close(bid)
    coordinator.retire(claim["id"])
    with pytest.raises(RuntimeError):
        coordinator.perform(claim)
    assert studio.report(bid)["swarm"]["state"] == "review"


def test_route_and_content_guards(ready, fo_home, repo):
    bid, _, calls = ready
    with pytest.raises(ValueError):
        swarm.prepare(bid, "scout")
    swarm.prepare(bid, "reader")
    (repo / "app.txt").write_text("uncommitted")
    swarm.launch(bid)
    coordinator.perform(coordinator.claim())
    assert "uncommitted" not in calls[0] and "hello" in calls[0]
    cfg = fo_home / "config.yaml"
    cfg.write_text(cfg.read_text().replace("local-test", "different-model"))
    coordinator.perform(coordinator.claim())
    assert len(calls) == 1
    assert studio.report(bid)["swarm"]["state"] == "paused"
    swarm.close(bid)
    assert not coordinator.claim()


def test_missing_telemetry_stays_unknown(ready):
    with ledger.db(write=True) as db:
        swarm.meter(db, "test", 0.05, dict(input_tokens=12, output_tokens=-4, input_tokens_details={"cached_tokens": 88}))
        assert tuple(db.execute("select * from studio_meter").fetchone()) == ("test", 50, 12, None, None)


def test_verified_handoff_and_private_git(ready, tmp_path, repo):
    bid, _, _ = ready
    (repo / "secret").write_text("never share")
    save = continuity.checkpoint(bid, "Inspect the wake")
    target = tmp_path / "handoff"
    bundle = continuity.export(save["id"], target)
    assert bundle["sha256"] == save["sha256"]
    checkout = tmp_path / "recovered"
    result = continuity.restore(target, bundle["sha256"], checkout)
    assert result["next_step"] == "Inspect the wake"
    assert (checkout / "app.txt").read_text() == "hello\n"
    assert not (checkout / "secret").exists()
    assert not coordinator.claim()
    with pytest.raises(ValueError):
        continuity.restore(target, bundle["sha256"], checkout)
    bare = tmp_path / "board.git"
    continuity.restore(target, bundle["sha256"], bare, bare=True)
    assert subprocess.check_output(["git", "-C", str(bare), "rev-parse", "main"]).decode().strip() == save["revision"]
    assert not subprocess.check_output(["git", "-C", str(bare), "remote"])
    (target / "project.pack").write_bytes(b"changed")
    with pytest.raises(ValueError):
        continuity.restore(target, bundle["sha256"], tmp_path / "corrupt")
    with pytest.raises(ValueError):
        continuity.restore(target, "bad", tmp_path / "tampered")


def test_visual_pairs_and_memory(ready, tmp_path, fo_home):
    from fusionopen import features
    features.change("visual_qa", True)
    bid, _, _ = ready
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    ids = []
    for path in (a, b):
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + path.name.encode())
        aid = artifacts.add("demo", path, "evidence")
        ids.append(aid)
        continuity.link(bid, aid, path.name, studio.report(bid)["head"])
    with pytest.raises(ValueError):
        continuity.pair(bid, ids[0], ids[0], "same")
    pair = continuity.pair(bid, *ids, "course 1 · frame 360")
    assert continuity.preview(pair, "after") == (b.read_bytes(), "image/png")
    note = continuity.judge(pair, "after", "Clearer crest")
    with pytest.raises(ValueError):
        continuity.judge(pair, "before", "overwritten")
    team.decide_note(note, True)
    assert "Clearer crest" in str(team.brief("demo"))
    save = continuity.checkpoint(bid, "review")
    continuity.export(save["id"], tmp_path / "saved", True)
    (tmp_path / "saved" / ids[0]).write_bytes(b"bad")
    with pytest.raises(ValueError):
        continuity.restore(tmp_path / "saved", save["sha256"], tmp_path / "broken")
    obj = artifacts.export(ids[1])
    artifacts._blob(fo_home / "artifacts", obj["digest"]).write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        continuity.preview(pair, "after")

def test_phone_round_pins_one_prepared_plan_and_honors_pause(ready):
    from fusionopen import companion, mobile
    bid, item, prompts = ready
    swarm.prepare(bid, "reader")
    def phone():
        grant = companion.issue("demo", "phone", "browser", ["control"], board=bid)
        return companion.login(grant["key"])[0]
    sid = phone()
    def command(action):
        return dict(op="round", version=companion.read(sid)["studio"]["round"]["version"], action=action)
    first = command("launch")
    swarm.prepare(bid, "reader", minutes=44)
    assert companion.read(sid)["studio"]["round"] is None
    with pytest.raises(ValueError):
        mobile.act(sid, first)
    sid = phone()
    launch = command("launch")
    coordinator.pause(True)
    with pytest.raises(ValueError):
        mobile.act(sid, launch)
    coordinator.pause(False)
    mobile.act(sid, launch)
    with pytest.raises(ValueError):
        mobile.act(sid, launch)
    pause = command("pause")
    # A worker can finish between the phone's last refresh and the operator's tap.
    assert coordinator.perform(coordinator.claim()).status == "answered"
    mobile.act(sid, pause)
    assert coordinator.claim() is None
    mobile.act(sid, command("launch"))
    with pytest.raises(ValueError):
        mobile.act(sid, pause)
    with ledger.db() as db:
        assert db.execute("select count(*) from jobs").fetchone()[0] == 4
    assert len(prompts) == 1


def test_phone_choice_cannot_be_forged_or_start_a_draft(ready):
    from fusionopen import companion, mobile, desk
    bid, item, prompts = ready
    q = desk.ask("demo", bid, item, "Foam?", ["Keep", "Remove"])["id"]
    grant = companion.issue("demo", "phone", "browser", ["choices"])
    sid = companion.login(grant["key"])[0]
    assert companion.read(sid)["studio"]["questions"][0]["id"] == q
    cmd = dict(op="answer", decision=q, answer="Keep")
    with pytest.raises(ValueError):
        mobile.act(sid, cmd | {"answer": "anything"})
    mobile.act(sid, cmd)
    assert not coordinator.claim()
    companion.revoke("demo", grant["id"])
    with pytest.raises(PermissionError):
        mobile.act(sid, cmd)
