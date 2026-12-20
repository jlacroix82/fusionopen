"""End-to-end offline checks. Fixtures use local Git and fake workers only."""
import json
import sys
import time

import pytest
import yaml

from fusionopen import coordinator, evidence, ledger, mcp_server, quality, studio, studio_quality, swarm, team
from fusionopen.cli import main
from .test_evidence import bundle, load, write
from .test_race_evidence import race
from .test_studio import board, perform, setup
from .test_swarm import ready

LIMITS = {"score": {"min": 15}, "cost": {"max": 1}}


def test_repeatable_history_cli_and_read_only_tools(bundle, capsys):
    main(["quality", "scan", "lab", "--limits", json.dumps(LIMITS)])
    result = json.loads(capsys.readouterr().out)
    rid = result["id"]
    assert result["checked"] == result["total"] == 2 and result["held"] == 1
    assert not result["visual_judgment"] and not result["rerun"]
    assert result["builds"][1]["failures"] == {"cost": "above maximum"}
    assert quality.scan("lab", reuse=rid) == result
    rows = mcp_server.quality_report("lab")["reports"]
    assert len(rows) == 1 and rows[0]["id"] == rid
    page = mcp_server.quality_report("lab", rid, limit=1)
    assert page["next_offset"] == 1 and "metrics" not in page["builds"][0]
    assert str(bundle) not in str(page)
    assert mcp_server.quality_report("lab", rid, offset=1)["next_offset"] is None
    assert mcp_server.quality_check("lab", rid, 1)["state"] == "within_limits"
    with pytest.raises(SystemExit) as exc:
        main(["quality", "check", "lab", rid, "2"])
    assert exc.value.code == 1
    assert not coordinator.snapshot()["jobs"]
    with pytest.raises(ValueError):
        quality.report("another", rid)
    with pytest.raises(ValueError):
        quality.page("lab", rid, limit=9)
    with ledger.db(write=True) as db:
        db.execute("update quality_reports set report='{}'")
    with pytest.raises(ValueError, match="changed"):
        quality.report("lab", rid)


def test_window_stops_at_requested_build_and_never_counts_gaps_as_passes(bundle):
    doc = load(bundle / "experiment.json")
    doc["builds"].extend(dict(doc["builds"][0], build=n) for n in range(3, 67))
    write(bundle / "experiment.json", doc)
    latest = quality.scan("lab")
    assert latest["earlier"] == 2 and latest["total"] == latest["held"] == 64
    assert latest["checked"] == 0 and latest["findings"][0]["key"] == "unverified"
    earlier = quality.scan("lab", through=2)
    assert earlier["checked"] == 2 and earlier["held"] == 0
    with pytest.raises(ValueError, match="limits"):
        quality.check("lab", earlier["id"], 2)


def test_protocol_and_byte_drift(bundle):
    one = quality.scan("lab", limits=LIMITS, through=1)
    assert quality.check("lab", one["id"], 2)["state"] == "held"
    both = quality.scan("lab", reuse=one["id"])
    doc = load(bundle / "experiment.json")
    path = bundle / "builds/2/measurements.json"
    data = load(path)
    data["series"]["score"]["protocol"] = "different"
    doc["builds"][1]["measurements_sha256"] = write(path, data)
    write(bundle / "experiment.json", doc)
    with pytest.raises(ValueError, match="changed"):
        quality.check("lab", both["id"], 2)
    again = quality.scan("lab", reuse=one["id"])
    assert again["id"] != both["id"]
    row = again["builds"][1]
    assert row["failures"]["score"] == "incompatible" and "protocol_change" in row["flags"]
    (bundle / "builds/1/artifact").write_bytes(b"tampered")
    fresh = quality.scan("lab", reuse=one["id"])
    assert fresh["builds"][0]["flags"] == ["unverified"]
    assert fresh["checked"] == 1 and fresh["builds"][1]["baseline"] is None
    assert fresh["builds"][1]["failures"]["score"] == "incompatible"
    assert quality.report("lab", both["id"]) == both


@pytest.mark.parametrize("limits", [
    {"unknown": {"min": 1}}, {"score": {"min": True}}, {"score": {"max": float("inf")}},
    {"score": {"min": 0, "max": 10}}, {"cost": {"execute": "echo nope"}}, [],
])
def test_only_known_numeric_limits(bundle, limits):
    with pytest.raises(ValueError):
        quality.scan("lab", limits=limits)
    assert not quality.history("lab")


def test_race_coverage_and_tradeoff(race):
    data = quality.scan("race", limits={"frame_p95_ms": {"max": 20}})
    assert (data["checked"], data["total"], data["held"]) == (1, 2, 2)
    assert data["builds"][0]["flags"] == ["missing_report"]
    assert data["builds"][1]["failures"] == {"frame_p95_ms": "above maximum"}
    before = evidence.verify("race", 10)
    after = json.loads(json.dumps(before))
    after["metrics"]["candidate_visual_score"]["value"] += 2
    after["metrics"]["bank_advantage_points"]["value"] -= 500
    assert quality._signals(after, before, True) == ["bank_decline", "proxy_tradeoff"]
    after["metrics"]["bank_advantage_points"]["samples"] = 1
    assert quality._signals(after, before, True) == ["protocol_change"]
    assert not quality._signals(before, None, False)


def test_submitted_lesson_must_be_reviewed_and_selected(setup, bundle):
    saved = quality.scan("lab", limits=LIMITS)
    nid = quality.propose("lab", saved["id"], "demo", saved["findings"][0]["key"])
    assert not team.brief("demo")["notes"]
    with pytest.raises(ValueError, match="published"):
        board(memory=[nid])
    team.decide_note(nid, True)
    assert studio.report(board())["memory"] == []
    assert saved["id"] in studio.report(board(memory=[nid]))["memory"][0]["source"]
    empty = quality.scan("lab")
    with pytest.raises(ValueError, match="numeric limits"):
        board(quality_report=empty["id"])
    assert len(studio.listing()) == 2 and not coordinator.claim()


@pytest.mark.parametrize("mode", ["ok", "wrong", "regression", "no_receipt"])
def test_end_to_end_pinned_integration(setup, bundle, fo_home, tmp_path, mode):
    script = tmp_path / "measure.py"
    script.write_text("""
import json, os, pathlib
v = os.environ
mode = """ + repr(mode) + """
assert "edited" in pathlib.Path("app.txt").read_text()
if mode != "no_receipt":
    score = dict(value=14 if mode == "regression" else 15, unit="points",
                 protocol="course", samples=2, aggregation="mean")
    data = dict(job=v["FUSIONOPEN_JOB"], revision="wrong" if mode=="wrong" else v["FUSIONOPEN_REVISION"],
                metrics={"score": score})
    pathlib.Path(v["FUSIONOPEN_QUALITY_FILE"]).write_text(json.dumps(data))
""")
    p = fo_home / "projects.yaml"
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    data["projects"]["demo"]["test"] = f'"{sys.executable}" "{script}"'
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    saved = quality.scan("lab", limits={"score": {"min": 15}})
    bid = board(quality_report=saved["id"])
    studio.add(bid, "Append", ["app.txt"])
    quality.scan("lab", limits={"score": {"min": 1}})
    prior = studio.report(bid)
    assert prior["gate"]["rules"] == saved["rules"]
    assert prior["gate"]["report"] in {x["id"] for x in quality.available()}
    setup[0].append("LGTM")
    studio.start(bid)
    assert perform("edit").status == "candidate"
    result = perform("review")
    final = mcp_server.studio_board(bid)
    receipt, = final["quality"]["receipts"]
    assert receipt["report"] == saved["id"] and receipt["revision"]
    assert "quality_limits" in setup[1][0][1]
    if mode == "ok":
        assert result.status == "integrated" and final["head"] == receipt["revision"]
        assert not receipt["failures"] and not final["quality"]["findings"]
        assert "quality_receipt" in setup[1][-1][1]
    else:
        assert result.status == "held" and final["head"] == prior["head"]
        assert [f["key"] for f in final["quality"]["findings"]] == ["quality_hold"]
        assert receipt["failures"] and setup[0] == ["LGTM"]
    assert not coordinator.claim()


def test_fail_closed_receipt(tmp_path):
    p = tmp_path / "receipt"
    for raw in (b'{"job":"x","job":"j"}', b"x"*65537):
        p.write_bytes(raw)
        with pytest.raises(ValueError):
            studio_quality._read(p, "tip", "j", {"score": {}})
    for sample in [dict(value=True), dict(samples=True), dict(value=float("nan")), {}]:
        metrics = {"score": evidence.metric(0, "s", "p", 1) | sample}
        write(p, dict(revision="tip", job="wrong" if not sample else "j", metrics=metrics))
        with pytest.raises(ValueError):
            studio_quality._read(p, "tip", "j", {"score": {}})


def test_board_diagnostics_use_outcomes_and_preserve_drafts(ready):
    bid, item, prompts = ready
    swarm.prepare(bid, "reader")
    assert studio.report(bid)["quality"] == {"receipts": [], "findings": []}
    with ledger.db(write=True) as con:
        con.execute("update briefs set answer='Test   Exactly' where board=? and slot=1", (bid,))
        con.execute("update briefs set answer='test exactly' where board=? and slot=2", (bid,))
        con.execute("""insert into gpu_runs(id,station,board,revision,kind,state,created,started)
                       values('gpu-test','example',?,'rev','capture','running',?,?)""",
                    (bid, time.time()-86400, time.time()-86400))
    result = mcp_server.studio_board(bid)
    assert {f["key"]: f["examples"] for f in result["quality"]["findings"]} == {
        "gpu_uncertain": ["gpu-test"], "repeated_answer": [2]}
    assert result["state"] == "draft" and not prompts and not coordinator.claim()
