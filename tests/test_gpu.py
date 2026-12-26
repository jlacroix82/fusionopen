import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import sys

import pytest

from fusionopen import coordinator, dashboard, desktops, gpu, gpu_agent, ledger, mcp_server, studio, visual
from fusionopen.cli import main
from .test_studio import board, setup
from .test_visual import png


HEADER = "Vulkan 1.4.312 - Forward+ - Using Device #0: NVIDIA - Test GPU"


def performance(p95=11000):
    return dict(size=[120, 80], log=HEADER + "\nPERF_US " + json.dumps(
        dict(samples=2500, p50=8000, p95=p95, p99=p95 + 2000)))


def capture(source="engine"):
    frames = []
    for cue in [0, 1500]:
        raw = png(240 if cue else 120)
        digest = hashlib.sha256(raw).hexdigest()
        f = dict(cue=cue, digest=digest, png=base64.b64encode(raw).decode())
        if source == "noca":
            f["observation"] = digest
        frames.append(f)
    return dict(size=[120, 80], log=HEADER, frames=frames)


def enroll(bid, name="station", source="engine", replay="course", width=120):
    from fusionopen import features
    features.change("gpu_replay", True)
    features.change("visual_qa", True)
    if source == "noca":
        features.change("desktop_control", True)
    return gpu.register(name, bid, source, width, 80, replay, "chase", [0, 1500])


def ready(bid, name="station", source="engine", p95=11000, **kwargs):
    profile = enroll(bid, name, source, **kwargs)
    s = gpu.connect(profile)
    rid = gpu.benchmark(name)["id"]
    assert gpu.claim(name, s) == dict(id=rid, kind="benchmark")
    result = gpu.finish(name, s, rid, dict(performance(p95), size=[profile["width"], profile["height"]]))
    assert result["p95"] == p95
    return s


def test_fps_budget_source_and_no_inference(setup):
    bid = board()
    lap = ready(bid, "laptop")
    ready(bid, "coordinator", "noca", 20100)
    p = mcp_server.gpu_plan(bid)
    assert p["advisory"] and p["selected"] == "laptop"
    assert gpu.plan(bid, 60, "noca")["selected"] is None
    assert gpu.plan(bid, 30, "noca")["selected"] == "coordinator"
    assert "session" not in json.dumps(p) and lap not in json.dumps(dashboard.state()["gpus"])
    gpu.disconnect("laptop", lap)
    assert gpu.plan(bid, 60)["selected"] is None
    with pytest.raises(ValueError, match="selection changed"):
        gpu.assign(bid, 30, expected="laptop")
    assert not coordinator.snapshot()["jobs"] and studio.report(bid)["state"] == "draft"
    assert all(r["kind"] == "benchmark" for r in gpu.history(bid))


def test_only_identical_replay_and_resolution_are_alternatives(setup):
    bid = board()
    ready(bid, "lower", width=119)
    ready(bid, "different", replay="different")
    ready(bid, "right", p95=16000)
    with pytest.raises(ValueError, match="reference"):
        gpu.plan(bid)
    assert gpu.plan(bid, preset="right")["selected"] == "right"
    assert gpu.plan(bid, preset="right", fps=64)["selected"] is None
    assert gpu.plan(board())["stations"] == []


def test_scope_freshness_and_disablement(setup):
    bid = board()
    profile = enroll(bid)
    with pytest.raises(ValueError, match="differs"):
        gpu.connect(dict(profile, revision="other"))
    with pytest.raises(ValueError, match="registered"):
        enroll(bid, "STATION")
    session = gpu.connect(profile)
    with pytest.raises(ValueError, match="already connected"):
        gpu.connect(profile)
    assert not gpu.plan(bid)["selected"]
    gpu.manage("station", "disable")
    with pytest.raises(ValueError):
        gpu.benchmark("station")
    gpu.manage("station", "enable")
    run = gpu.benchmark("station")
    gpu.claim("station", session)
    gpu.finish("station", session, run["id"], performance())
    with ledger.db(write=True) as con:
        con.execute("update gpu_stations set measured=0")
    assert gpu.listing()[0]["state"] == "needs benchmark"
    with ledger.db(write=True) as con:
        con.execute("update gpu_stations set seen=0")
    assert gpu.listing()[0]["state"] == "offline"
    newer = gpu.connect(profile)
    gpu.disconnect("station", session)
    assert gpu.listing()[0]["state"] == "needs benchmark"
    with pytest.raises(ValueError):
        gpu.claim("station", session)
    gpu.disconnect("station", newer)
    gpu.manage("station", "forget")
    assert not gpu.listing()


def test_atomic_choice_and_claim(setup):
    bid = board()
    s = ready(bid)

    def attempt(i):
        try:
            return gpu.assign(bid)["id"]
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(filter(None, pool.map(attempt, range(4))))
    assert len(runs) == 1
    with ThreadPoolExecutor(max_workers=3) as pool:
        claims = list(filter(None, pool.map(lambda _: gpu.claim("station", s), range(3))))
    assert claims == [dict(id=runs[0], kind="capture")]
    with pytest.raises(ValueError):
        gpu.manage("station", "disable")
    take = gpu.finish("station", s, runs[0], capture())
    assert take == gpu.history(bid)[0]["result"]
    assert visual.frame(bid, take, 1500) == png(240)
    with pytest.raises(ValueError):
        gpu.finish("station", s, runs[0], capture())


def test_no_blind_retry_after_disconnect(setup):
    bid = board()
    s = ready(bid)
    rid = gpu.assign(bid)["id"]
    gpu.claim("station", s)
    gpu.disconnect("station", s)
    with pytest.raises(ValueError):
        gpu.manage("station", "recover", rid)
    with ledger.db(write=True) as con:
        con.execute("update gpu_runs set started=0 where id=?", (rid,))
    assert gpu.listing()[0]["state"] == "uncertain"
    with pytest.raises(ValueError):
        gpu.finish("station", s, rid, capture())
    with pytest.raises(ValueError):
        gpu.manage("station", "recover", "wrong")
    gpu.manage("station", "recover", rid)
    assert gpu.history(bid)[0]["state"] == "recovered"
    assert gpu.listing()[0]["benchmark"] is None


def test_pause_revision_expiry_and_cancellation(setup):
    bid = board()
    s = ready(bid)
    gpu.assign(bid)
    coordinator.pause(True)
    assert not gpu.claim("station", s)
    assert not gpu.plan(bid)["selected"]
    coordinator.pause(False)
    gpu.assign(bid)
    with ledger.db(write=True) as con:
        con.execute("update gpu_runs set created=0 where state='queued'")
    assert gpu.claim("station", s) is None
    assert "expired" in {r["state"] for r in gpu.history(bid)}
    rid = gpu.assign(bid)["id"]
    gpu.manage("station", "cancel", rid)
    assert not gpu.claim("station", s)
    gpu.assign(bid)
    with ledger.db(write=True) as con:
        con.execute("update studios set head='moved' where id=?", (bid,))
    assert not gpu.claim("station", s)
    assert gpu.listing()[0]["state"] == "revision changed"


@pytest.mark.parametrize("bad", ["llvmpipe", "SwiftShader", "Microsoft Basic Render Driver", "CPU"])
def test_no_software_renderer_or_recording(bad):
    log = performance()["log"]
    for invalid in [log.replace("Test GPU", bad), log.replace("Forward+", "Compatibility"),
                    log.replace("2500", "1"), log.replace("11000", "0"),
                    log + "\nEncoding time: 1", log + "\nERROR: incomplete", log + "\n" + log]:
        with pytest.raises(ValueError):
            gpu.measurement(invalid)


def test_incomplete_or_unverified_noca_never_attaches(setup):
    bid = board()
    s = ready(bid, source="noca")
    run = gpu.assign(bid)["id"]
    gpu.claim("station", s)
    for fault in ["missing", "identity", "digest", "geometry", "cue"]:
        report = capture("noca")
        if fault == "missing":
            del report["frames"][1]["observation"]
        elif fault == "identity":
            report["log"] += " 2"
        elif fault == "digest":
            report["frames"][0]["digest"] = "0" * 64
        elif fault == "geometry":
            report["size"] = [121, 80]
        else:
            report["frames"][1]["cue"] = 1400
        with pytest.raises(ValueError):
            gpu.finish("station", s, run, report)
        assert not studio.report(bid)["visual"]["takes"]
    take = gpu.finish("station", s, run, capture("noca"))
    assert visual.frame(bid, take, 0) == png(120)
    assert gpu.history(bid)[0]["result"] == take


def test_recheck_pause_at_commit(setup, monkeypatch):
    bid = board()
    s = ready(bid)
    rid = gpu.assign(bid)["id"]
    gpu.claim("station", s)
    real = visual.record

    def pause(*args, **kwargs):
        coordinator.pause(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(visual, "record", pause)
    with pytest.raises(ValueError, match="paused"):
        gpu.finish("station", s, rid, capture())
    assert not studio.report(bid)["visual"]["takes"]
    gpu.failed("station", s, rid)
    coordinator.pause(False)
    assert gpu.listing()[0]["state"] == "needs benchmark"


def test_cli_and_private_link(setup, capsys, monkeypatch):
    from fusionopen import features
    features.change("gpu_replay", True)
    bid = board()
    capsys.readouterr()
    main(["gpu", "register", "sample", bid, "--source", "engine", "--width", "120", "--height", "80",
          "--replay", "A", "--camera", "B", "--cues", "0", "1500"])
    p = json.loads(capsys.readouterr().out)
    output = io.BytesIO()
    monkeypatch.setattr(gpu.uuid, "uuid4", lambda: type("ID", (), {"hex": "a" * 32}))
    lines = [dict(profile=p, auto=True), "poll", dict(id="gpu-" + "a"*16, report=performance()), "bye"]
    gpu_agent.link(io.BytesIO(b"".join(json.dumps(line).encode()+b"\n" for line in lines)), output)
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    assert replies[1]["kind"] == "benchmark" and replies[2] == {"ok": True}
    assert gpu.listing()[0]["state"] == "offline"
    assert gpu.listing()[0]["benchmark"]["p95"] == 11000
    main(["gpu", "plan", bid])
    assert json.loads(capsys.readouterr().out)["selected"] is None


def test_driver_operations_are_fixed(tmp_path):
    script = tmp_path / "stub.py"
    raw = base64.b64encode(png(110)).decode()
    script.write_text("import sys,base64,json\nfrom pathlib import Path\n"
                      "dest=Path(sys.argv[2])\n"
                      f"(dest/'0.png').write_bytes(base64.b64decode({raw!r}))\n"
                      f"(dest/'report.json').write_text(json.dumps({performance()!r}))\n")
    args = [sys.executable, str(script)]
    p = dict(source="engine", cues=[0])
    report = gpu_agent._driver(args, p, "capture", tmp_path)
    assert report["frames"][0]["png"] == raw
    with pytest.raises(ValueError):
        gpu_agent._driver(args, p, "arbitrary", tmp_path)


def test_reject_conflicting_desktop(setup, monkeypatch):
    from fusionopen import features
    features.change("desktop_control", True)
    bid = board()
    enroll(bid, "MyStation")
    monkeypatch.setattr(desktops.noca, "credentials", lambda *_: (None, "token"))
    with pytest.raises(ValueError):
        desktops.register("mystation", "demo", "https://127.0.0.1", "ca", "token")
    desktops.register("other", "demo", "https://127.0.0.1", "ca", "token")
    with pytest.raises(ValueError):
        enroll(bid, "Other")
