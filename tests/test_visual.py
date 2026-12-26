import base64
import hashlib
import io
import json
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from PIL import Image
import pytest

from fusionopen import (artifacts, continuity, coordinator, dashboard, desktops, ledger, mcp_server,
                        noca, studio, team, visual)
from fusionopen.adapters import api_model
from fusionopen.adapters.base import Result
from fusionopen.cli import main
from .test_studio import board, setup
from .test_swarm import ready


@pytest.fixture(autouse=True)
def enable_desktop_control(fo_home):
    from fusionopen import features
    features.change("desktop_control", True)
    features.change("visual_qa", True)


def png(mark=0, width=120):
    im = Image.new("RGB", (width, 80), "black")
    im.paste((mark, 0, 0), (0, 0, width // 2, 80))
    with io.BytesIO() as out:
        im.save(out, "PNG")
        return out.getvalue()


def sample(bid, path, value=255, camera="chase", cue=1500, width=120):
    path.write_bytes(png(value, width))
    aid = artifacts.add("demo", path, "evidence")
    continuity.link(bid, aid, "baseline", studio.report(bid)["head"])
    return visual.sample_file(bid, aid, "route 2", camera, [cue])


@pytest.fixture
def desktop(ready, monkeypatch, tmp_path):
    bid, _, _ = ready
    monkeypatch.setattr(noca, "credentials", lambda *_: (None, "very-private"))
    desktops.register("render", "demo", "https://127.0.0.1", "ca.pem", str(tmp_path / "client-token"))
    return bid


@pytest.mark.parametrize("address", [
    "http://127.0.0.1", "https://1.1.1.1", "https://127.0.0.1@public.example", "https://test:pass@127.0.0.1",
    "https://localhost", "https://127.0.0.1/screenshot", "https://127.0.0.1?token=x", "https://169.254.169.254",
])
def test_controller_rejects_untrusted_destinations(address):
    with pytest.raises(ValueError):
        noca.endpoint(address)
    assert noca.endpoint("https://[::1]") == "https://[::1]:8000"
    assert noca.endpoint("https://100.100.10.4:443/") == "https://100.100.10.4:443"


def test_artifact_reference_and_inline_integrity(monkeypatch):
    data = png()
    ref = dict(disposition="artifact", artifact_id="artifact_Xyz2", decoded_bytes=len(data),
               sha256=hashlib.sha256(data).hexdigest(), media_type="image/png")
    client = object.__new__(noca.Computer)
    calls = []

    def request(path, **kwargs):
        calls.append(path)
        if path == "/screenshot/":
            return {"state": {"image": ref, "header": {"state_id": "state_1234"}}}
        assert kwargs == {"binary": True}
        return data

    monkeypatch.setattr(client, "_request", request)
    assert client.screenshot() == (data, "state_1234")
    assert calls == ["/screenshot/", "/artifacts/artifact_Xyz2"]
    ref["artifact_id"] = "../debug"
    with pytest.raises(ValueError):
        client.screenshot()
    assert len(calls) == 3
    ref.update(disposition="inline", base64=base64.b64encode(data).decode())
    assert client.screenshot()[0] == data
    ref["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="integrity"):
        client.screenshot()


def test_button_requires_fresh_reference_and_dispatch(monkeypatch):
    client = object.__new__(noca.Computer)
    client.button = noca.button_pin(png(100), 60, 40)
    calls = []
    monkeypatch.setattr(client, "screenshot", lambda: (png(200), "state_abcd"))

    def refuse(path, request):
        calls.append((path, request))
        return dict(base_state_id="state_abcd", results=[dict(action="click", dispatched=False)])

    monkeypatch.setattr(client, "_request", refuse)
    with pytest.raises(ValueError, match="changed"):
        client.trigger()
    assert not calls
    monkeypatch.setattr(client, "screenshot", lambda: (png(100), "state_abcd"))
    with pytest.raises(ValueError, match="dispatch"):
        client.trigger()
    assert len(calls) == 1 and calls[0][0] == "/mouse/click"
    assert calls[0][1]["target"] == {"point": {"space": "capture_px", "x": 60, "y": 40}}


def test_dashboard_profile_is_local_and_read_only(ready, fo_home, monkeypatch):
    monkeypatch.setattr(noca, "credentials", lambda *_: (None, "secret"))
    profile = fo_home / "controllers" / "replay"
    profile.mkdir(parents=True)
    entry = profile / "controller.json"
    props = dict(project="demo", endpoint="https://127.0.0.1")
    entry.write_text(json.dumps(dict(props, button=[25, 33])))
    for missing in ("../replay", "replay"):
        with pytest.raises(ValueError):
            desktops.import_profile(missing)
    entry.write_text(json.dumps(props))
    assert desktops.import_profile("replay") == "replay"
    assert desktops.listing()[0]["trigger"] is False


def test_registration_and_exclusive_leases(desktop):
    bid = desktop
    with pytest.raises(ValueError):
        desktops.register("alias", "demo", "https://127.0.0.1:8000", "a", "b")
    assert "client-token" not in json.dumps(dashboard.state(), default=str)
    assert "endpoint" not in desktops.listing()[0]

    def grab(_):
        try:
            return desktops.reserve("render", bid)
        except ValueError:
            return None

    with ThreadPoolExecutor(4) as pool:
        winners = [x for x in pool.map(grab, range(4)) if x]
    assert len(winners) == 1
    lease = winners[0]["lease"]
    with pytest.raises(ValueError):
        desktops.release("render", "old")
    with pytest.raises(ValueError):
        desktops.manage("render", "disable")
    with ledger.db(write=True) as con:
        con.execute("update desktops set expires=?,busy='stuck'", (time.time() - 1,))
    assert desktops.listing()[0]["state"] == "uncertain"
    assert grab(1) is None
    with pytest.raises(ValueError):
        desktops.release("render", lease)
    desktops.release("render", lease, recovered=True)
    desktops.manage("render", "disable")
    assert grab(1) is None
    desktops.manage("render", "enable")
    desktops.manage("render", "forget")
    assert not desktops.listing()


def test_desktop_captures_and_failure_are_atomic(desktop, monkeypatch):
    bid = desktop
    lease = desktops.reserve("render", bid)["lease"]
    rev = studio.report(bid)["head"]
    args = ("render", lease, bid, rev, "lap", "chase", [0, 10])
    with pytest.raises(ValueError, match="observation"):
        desktops.capture(*args, trigger=True)
    responses = iter([png(), b"invalid", png(), png(128)])
    monkeypatch.setattr(noca.Computer, "screenshot", lambda self: (next(responses), "state_1234"))
    coordinator.pause(True)
    with pytest.raises(ValueError, match="paused"):
        desktops.capture(*args)
    coordinator.pause(False)
    with pytest.raises(ValueError, match="PNG"):
        desktops.capture(*args)
    assert not artifacts.listing()
    take = desktops.capture(*args)
    assert visual.frame(bid, take, 10) == png(128)
    assert desktops.listing()[0]["state"] == "reserved"
    desktops.release("render", lease)
    with pytest.raises(ValueError):
        desktops.capture(*args)
    assert not studio.report(bid)["jobs"]
    assert not coordinator.claim()


def test_matched_frames_metrics_and_published_labels(ready, tmp_path):
    bid, _, _ = ready
    a, b = [sample(bid, tmp_path / "still.png", i) for i in (0, 255)]
    pair, = visual.compare(bid, a, b, "Can you read the next ramp?", 20)
    q = mcp_server.visual_qa(bid)["checks"][0]
    assert q["metrics"]["changed_pct"] == 50 and q["metrics"]["flagged"]
    assert q["metrics"]["mean_error"] == 42.5
    assert continuity.preview(pair, "after")[0] == png(255)
    with pytest.raises(ValueError, match="already"):
        visual.compare(bid, a, b, "Repeat")
    note = continuity.judge(pair, "after", "Better separation")
    out = tmp_path / "labels"
    with pytest.raises(ValueError, match="published"):
        visual.export(bid, out)
    assert not out.exists()
    team.decide_note(note, True)
    assert visual.export(bid, out) == {"examples": 1}
    record = json.loads((out / "preferences.jsonl").read_text())
    assert record["decision"] == "after" and (out / record["after"]["file"]).read_bytes() == png(255)
    assert mcp_server.visual_qa(bid)["preferences"] == {pair: "after"}
    with pytest.raises(FileExistsError):
        visual.export(bid, out)


def test_protocol_is_board_bound_and_rejects_misalignment(ready, tmp_path):
    bid, _, _ = ready
    path = tmp_path / "sample.png"
    a = sample(bid, path, 0)
    for changes in (dict(camera="aerial"), dict(cue=200), dict(width=130)):
        b = sample(bid, path, **changes)
        with pytest.raises(ValueError):
            visual.compare(bid, a, b, "Cue check")
    with pytest.raises(ValueError):
        visual.compare(board(), a, b, "Cross board")
    b = sample(bid, path)
    with pytest.raises(ValueError):
        visual.compare(bid, a, b, "Bad region", region=[110, 0, 50, 55])
    assert not studio.report(bid)["library"]["pairs"]
    visual.compare(bid, a, b, "Right half unchanged", region=[60, 0, 60, 80])
    metrics = mcp_server.visual_qa(bid)["checks"][0]["metrics"]
    assert metrics["changed_pct"] == 0 and metrics["identical"]
    with ledger.db() as db:
        file = studio.report(bid)["visual"]["takes"][0]["frames"][0]
        artifacts._blob(artifacts._root(db), file["digest"]).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="changed"):
        visual.frame(bid, a, 1500)


def test_review_uses_cluster_and_does_not_vote(ready, tmp_path, monkeypatch):
    bid, _, _ = ready
    a, b = [sample(bid, tmp_path / "frame.png", x) for x in (1, 90)]
    pair, = visual.compare(bid, a, b, "Ramp")
    with pytest.raises(ValueError):
        visual.review(bid, pair, "judge")
    calls = []

    def inspect(cfg, worker, prompt, *, image):
        calls.append((worker.name, Image.open(io.BytesIO(base64.b64decode(image))).size))
        return Result("reader", True, "Ramp visible.", meta={"usage": {"total_tokens": 36}})

    monkeypatch.setattr(api_model, "complete", inspect)
    coordinator.pause(True)
    rid = visual.review(bid, pair, "reader")
    with pytest.raises(ValueError):
        visual.review(bid, pair, "reader")
    assert not coordinator.claim() and not calls
    coordinator.pause(False)
    assert coordinator.perform(coordinator.claim(rid)).status == "answered"
    assert calls == [("reader", (240, 80))]
    row = mcp_server.visual_qa(bid)
    assert row["advice"][0]["tokens"] == 36 and row["preferences"][pair] is None
    assert not team.brief("demo")["notes"]


def test_sampling_cues_and_cli(ready, tmp_path, capsys):
    bid, _, _ = ready
    rev = studio.report(bid)["head"]
    for cues in ([], [1, 1], [1.5], [-2], [5, 2], [120001], list(range(13))):
        with pytest.raises(ValueError):
            visual.protocol(bid, rev, "a", "b", cues)
    with pytest.raises(ValueError):
        visual.protocol(bid, "bad", "a", "b", [0])
    capsys.readouterr()
    main(["qa", "show", bid])
    assert json.loads(capsys.readouterr().out) == dict(checks=[], takes=[], reviews=[])
    main(["desktop", "list"])
    assert json.loads(capsys.readouterr().out) == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="optional decoder not installed")
def test_ffmpeg_replay_repeats(ready, tmp_path):
    bid, _, _ = ready
    path = tmp_path / "source.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=120x80:rate=5",
                    "-frames:v", "5", "-threads", "1", "-c:v", "mpeg4", str(path)], check=True)
    aid = artifacts.add("demo", path, "evidence")
    continuity.link(bid, aid, "test clip", studio.report(bid)["head"])
    a, b = [visual.sample_file(bid, aid, "test", "fixed", [0, 400]) for _ in range(2)]
    offset = visual.sample_file(bid, aid, "test", "fixed", [0], start_ms=400)
    assert visual.frame(bid, a, 400) == visual.frame(bid, offset, 0)
    assert visual.frame(bid, a, 0) != visual.frame(bid, a, 400)
    assert len(visual.compare(bid, a, b, "Same?")) == 2
    assert all(c["metrics"]["identical"] for c in mcp_server.visual_qa(bid)["checks"])
    with pytest.raises(ValueError, match="decode"):
        visual.sample_file(bid, aid, "test", "fixed", [0, 1100])
    assert len(studio.report(bid)["visual"]["takes"]) == 3
