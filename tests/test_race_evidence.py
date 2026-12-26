"""Synthetic race evidence, independent of any running lab or game assets."""
import json

import pytest

from fusionopen import evidence, race_evidence
from .test_evidence import PNG, load, write


@pytest.fixture
def race(fo_home, tmp_path):
    from fusionopen import features
    features.change("game_evidence", True)
    root = tmp_path / "race"
    archive = "Breakwater-Night-10.zip"
    sha = write(root / "ready" / archive, b"example")
    events = []

    def log(name, lines):
        digest = write(root / "evidence" / name / "godot.log", ("\n".join(lines) + "\n").encode())
        events.append(dict(event="test", test=name, ok=True, exit=0, log_hash=digest))

    bank = dict(points=12000, seconds=42, gates=48)
    speed = dict(points=2000, seconds=39, gates=48)
    pilot = dict(points=40000, seconds=42, misses=17, challenges=2)
    performance = dict(p50=17000, p95=36000, p99=41000, samples=1440)
    log("night10final", ['RACE_END ["finish"]', "PERF_US " + json.dumps(performance),
                         "SURGE_RUN " + json.dumps(pilot)] +
        ["FRAME " + json.dumps([at, 0]) for at in race_evidence.SNAPS])
    for i in range(5):
        write(root / race_evidence.frame_path(10, i), PNG)
    pairs, winners = [], []
    for i in range(8):
        for name, data in [(f"night10course{i}", bank), (f"surf10aab{i}score", bank),
                           (f"surf10aab{i}speed", speed)]:
            log(name, ["SURGE_INPUT_PASS", "BREAKWATER_PLAYTEST_PASS", "SURGE_RUN " + json.dumps(data)])
        pairs.append(dict(course=i+1, score=bank, speed=speed, deltaPoints=10000, deltaSeconds=3))
        trial = f"view10_{i:03d}"
        perf = dict(samples=95, p95=18000, p99=466000)
        log(trial, ["PERF_US " + json.dumps(perf)])
        images = [trial + "/frame00042.png", trial + "/frame00111.png"]
        hashes = [write(root / "evidence" / file, PNG) for file in images]
        winners.append(dict(mood=i, trial=trial, ok=True, score=80+i, perf=perf, images=images,
                            sha256=hashes, diagnostics=[dict(ok=True, score=80+i)] * 2))
    write(root / "reports/night10-surge.json",
          dict(round=10, sha256=sha, pilot=pilot, performance=performance, images=[dict(ok=True)] * 4,
               tests=[bank] * 8, ab=dict(results=pairs, courses=8, points=10000, seconds=3, both=8)))
    write(root / "reports/night10-lineage.json", dict(winners=winners))
    report = dict(round="10", edition="Surge", file=archive, score=83.5, sha256=sha)
    write(root / "reports/overnight.json", dict(phase="testing", round=11, errors=[], updated="now",
          deadline_et="tomorrow", proposals=[dict(round="2"), report, dict(round="11preview")]))
    write(root / "logs/events.jsonl", b"".join(json.dumps(row).encode() + b"\n" for row in events) + b'{"test":')
    evidence.register("race", root, "godot-race", True)
    return root


def test_race_verification_separates_previews_from_final(race):
    status = evidence.status("race")
    assert status["latest"] == 10 and status["without_race_reports"] == [2] and status["telemetry"]["stale"]
    data = evidence.verify("race", 10)
    m = data["metrics"]
    assert m["bank_advantage_points"] == evidence.metric(10000, "points", "paired_courses", 8, "mean")
    assert m["candidate_visual_score"]["value"] == 83.5 and data["previews"][-1]["score"] == 87
    assert m["frame_p99_ms"] == evidence.metric(41, "ms", "final_race", 1440, "p99")
    assert data["previews"][0]["p99_ms"] == 466 and data["previews"][0]["samples"] == 95
    assert evidence.frame("race", 10, 4, data["frame_digests"][4]) == PNG
    assert data["producer_frame_checks"]["passed"] == 4 and not data["visual_judgment"]


@pytest.mark.parametrize("fault", ["strategy", "timing", "preview", "log", "image", "archive", "receipt"])
def test_race_inconsistencies_stop_verification(race, fault):
    path = race / "reports/night10-surge.json"
    data = load(path)
    if fault == "strategy":
        data["ab"]["points"] = 10001
    elif fault == "timing":
        data["performance"]["p99"] = 466000
    elif fault == "preview":
        index = race / "reports/overnight.json"
        summary = load(index)
        summary["proposals"][1]["score"] = 87
        write(index, summary)
    elif fault == "log":
        write(race / "evidence/surf10aab5speed/godot.log", b"edited")
    elif fault == "image":
        write(race / "evidence/view10_004/frame00111.png", b"bad")
    elif fault == "archive":
        write(race / "ready/Breakwater-Night-10.zip", b"changed")
    elif fault == "receipt":
        write(race / "logs/events.jsonl", b"")
    write(path, data)
    with pytest.raises(ValueError):
        evidence.verify("race", 10)
