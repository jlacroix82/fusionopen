import base64
import hashlib
import json
import time

import pytest
import yaml

from fusionopen import (assessment, briefing, config, coordinator, director, engine, evidence,
                        ledger, mcp_server as mcp, objectives)
from fusionopen.adapters.base import Result
from fusionopen.cli import main
from .test_director import choice, draft, lab, run

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=")


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = value if isinstance(value, bytes) else json.dumps(value).encode()
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


@pytest.fixture
def bundle(fo_home, tmp_path):
    root = tmp_path / "measurements"
    builds = []
    for i in (1, 2):
        p = root / f"builds/{i}"
        sha = write(p / "artifact", f"build{i}".encode())
        image = write(p / "frame-0.png", PNG)
        series = {"score": {"protocol": "course", "values": [20, i * 10], "unit": "points", "aggregation": "mean"},
                  "cost": {"protocol": "course", "values": [i], "unit": "ms", "aggregation": "max"}}
        ref = write(p / "measurements.json", {"build": i, "sha256": sha, "series": series, "frames": [image]})
        builds.append(dict(build=i, sha256=sha, measurements_sha256=ref, metrics={"score": 10 + i * 5, "cost": i}))
    write(root / "experiment.json", dict(schema=1, builds=builds, phase="testing", updated="yesterday"))
    evidence.register("lab", root, frames=True)
    return root


def test_cli_and_tools_are_advisory(bundle, capsys):
    main(["evidence", "register", "lab", str(bundle), "--local-frames"])
    assert json.loads(capsys.readouterr().out)["latest"] == 2
    assert mcp.experiment_status() == {"experiments": ["lab"]}
    assert "folder" not in mcp.experiment_status("lab")
    assert mcp.compare_builds("lab", 1, 2)["deltas"] == {"score": 5, "cost": 1}
    assert mcp.verify_evidence("lab", 2)["rerun"] is False
    visual = mcp.visual_review("lab", 2)
    assert not visual["visual_judgment"] and evidence.frame("lab", 2, 0, visual["frame_digests"][0]) == PNG
    result = mcp.challenge_assessment("lab", 1, 2, {"score": 19, "cost": 2})["evaluation"]
    assert result["matched"] == 1 and result["total"] == 2
    suggestion = mcp.propose_experiment("lab", 2, "reduce latency", "use a cache", "cost", 1, {"score": {"min": 18}})
    assert not suggestion["assigned"] and suggestion["condition"] == "<="
    with pytest.raises(ValueError):
        mcp.propose_experiment("lab", 2, "reduce latency", "use a cache", "cost", 1, {"score": {"min": True}})
    assert not coordinator.snapshot()["jobs"]


@pytest.mark.parametrize("field,value", [
    ("unit", "seconds"), ("protocol", "preview"), ("values", [20]), ("aggregation", "min")])
def test_no_mixing_protocols(bundle, field, value):
    p = bundle / "builds/2/measurements.json"
    raw = load(p)
    raw["series"]["score"][field] = value
    index = load(bundle / "experiment.json")
    index["builds"][-1]["measurements_sha256"] = write(p, raw)
    write(bundle / "experiment.json", index)
    pair = evidence.compare("lab", 1, 2)
    assert pair["incomparable"] == ["score"] and "score" not in pair["deltas"]
    assert assessment.grade(pair, {"score": 20})["findings"][0]["result"] == "incomparable"


@pytest.mark.parametrize("name", ["artifact", "frame-0.png", "measurements.json"])
def test_changed_bytes_fail_closed(bundle, name):
    (bundle / "builds/2" / name).write_bytes(b'{"bad":')
    with pytest.raises(ValueError):
        evidence.compare("lab", 1, 2)


def test_source_access_and_parsing(bundle, tmp_path):
    for value in ["../lab", "C:/file", ".", "x/y", "", "lab\n"]:
        with pytest.raises(ValueError):
            evidence.status(value)
    for value in [True, -1, 0, "2", 1.5, 3]:
        with pytest.raises(ValueError):
            evidence.verify("lab", value)
    for raw in (b'{"x":1,"x":2}', b'{"value":NaN}', b'{"value":'):
        with pytest.raises(ValueError):
            evidence.decode(raw)
    evidence.register("private", bundle)
    with pytest.raises(ValueError):
        evidence.frame("private", 1, 0, evidence.digest(PNG))
    with pytest.raises(ValueError):
        evidence.register("private", bundle, frames=True)
    with pytest.raises(ValueError):
        evidence.frame("lab", 2, 0, "0"*64)
    write(bundle / "builds/2/frame-1.png", PNG)
    with pytest.raises(ValueError, match="unlisted"):
        evidence.frame("lab", 2, 1, evidence.digest(PNG))
    with pytest.raises(ValueError):
        evidence.compare("lab", 2, 1)
    with pytest.raises(ValueError):
        assessment.challenge("lab", 1, 2, {"score": float("inf")})


def test_linked_data_is_rejected(bundle, tmp_path):
    private = tmp_path / "private"
    artifact = bundle / "builds/2/artifact"
    artifact.rename(private)
    try:
        artifact.symlink_to(private)
    except OSError:
        pytest.skip("user cannot create symlinks")
    with pytest.raises(ValueError, match="links"):
        evidence.verify("lab", 2)


def test_director_scores_claims_without_assigning_edits(lab, bundle, repo, capsys):
    replies, prompts = lab
    oid = draft()
    replies.append(choice() | {"claims": {"cost": 2, "score": 15}})
    main(["evidence", "evaluate", "lab", "1", "2", "--objective", oid, "--file", "app.txt"])
    assert run().status == "answered"
    review = director.report(oid)["reviews"][0]
    snapshot = review["evidence"]
    assert "required_claims" in prompts[0] and "check_scope" in prompts[0]
    assert snapshot["evaluation"]["matched"] == 1 and snapshot["evaluation"]["total"] == 2
    assert not snapshot["checked"] and snapshot["compared"]["candidate"]["build"] == 2
    assert "private log line" not in prompts[0]
    assert briefing.report()["directors"][0]["graded"] == 2
    assert evidence.status("lab")["evaluations"][0]["matched"] == 1
    from fusionopen import quality
    row = quality.scan("lab")["builds"][1]
    assert row["claims"] == {"matched": 1, "total": 2} and "claim_gap" in row["flags"]
    assert not coordinator.claim() and (repo / "app.txt").read_text() == "hello\n"


def test_changed_evidence_withheld_before_call(lab, bundle):
    oid = draft()
    assessment.start(oid, "lab", 1, 2, ["app.txt"])
    (bundle / "builds/2/artifact").write_bytes(b"oops")
    run()
    assert not lab[1] and not coordinator.claim()
    assert "invalid" in director.report(oid)["reviews"][0]["decision"]["assessment"]


def test_independent_challenge_is_bound_to_comparison(lab, bundle, fo_home, monkeypatch):
    cfg = yaml.safe_load((fo_home/"config.yaml").read_text())
    cfg["workers"]["other"] = dict(type="api", provider="local", model="distinct")
    (fo_home/"config.yaml").write_text(yaml.safe_dump(cfg))
    oid = draft()
    lab[0].append(choice("finish") | {"claims": {"score": 20, "cost": 2}})
    assessment.start(oid, "lab", 1, 2, ["app.txt"])
    run()
    same = draft(request_key="again")
    with pytest.raises(ValueError, match="distinct"):
        assessment.start(same, "lab", 1, 2, ["app.txt"], challenge_id=oid)
    assert not coordinator.claim()
    second = draft(planner="other", request_key="different")
    assessment.start(second, "lab", 1, 2, ["app.txt"], challenge_id=oid)
    calls = []

    def respond(cfg, worker, prompt, path, readonly):
        calls.append((worker.name, "prior_opinion" in prompt, readonly))
        return Result("other", True, json.dumps(choice("hold") | {"claims": {"score": 20}}))
    monkeypatch.setattr(engine, "run_worker", respond)
    run()
    assert calls == [("other", True, True)]
    review = director.report(second)["reviews"][0]
    assert review["evidence"]["challenging"] == oid
    assert review["evidence"]["evaluation"]["matched"] == 1
    assert not coordinator.claim()


def test_frames_need_loopback_and_owner_opt_in(lab, bundle, fo_home, monkeypatch):
    from fusionopen import loopback
    oid = draft()
    with pytest.raises(ValueError, match="loopback"):
        assessment.start(oid, "lab", 1, 2, ["app.txt"], frame=0)
    cfg = yaml.safe_load((fo_home/"config.yaml").read_text())
    cfg["providers"]["local"]["kind"] = "loopback"
    (fo_home/"config.yaml").write_text(yaml.safe_dump(cfg))
    oid = draft(request_key="visual")
    evidence.register("private", bundle)
    with pytest.raises(ValueError, match="disabled"):
        assessment.start(oid, "private", 1, 2, ["app.txt"], frame=0)
    calls = []

    def reply(prov, url, *, body, timeout):
        calls.append(body["messages"][-1]["content"][1]["image_url"]["url"])
        return {"choices": [{"message": {"content": json.dumps(choice("finish") | {"claims": {"score": 20, "cost": 2}})}}]}
    monkeypatch.setattr(loopback, "fetch", reply)
    assessment.start(oid, "lab", 1, 2, ["app.txt"], frame=0)
    run()
    assert calls == ["data:image/png;base64," + base64.b64encode(PNG).decode()]
    assert director.report(oid)["reviews"][0]["evidence"]["frame_sha256"] == evidence.digest(PNG)
    assert director.report(oid)["visual"]
    assert not coordinator.claim()
