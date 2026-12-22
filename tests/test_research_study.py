import json
from datetime import datetime, timedelta

import pytest

from fusionopen import (companion, config, inference, inference_replay as replay, ledger, mcp_server,
                        research, research_source as source, research_study as study)
from fusionopen.cli import main
from .test_inference import lab


def waves(count=12, jobs=4):
    start = datetime(2026, 1, 1)
    return {f"private-{i}": dict(
        finished=True, window=(start+timedelta(hours=i)).isoformat(),
        last=(start+timedelta(hours=i, minutes=5)).isoformat(), mode="codex-tp8 --slots 128",
        decodes=123, duration=120, peakServer=jobs, prompt="never share me",
        jobs=[[f"secret-{n}", 0, 120, "answered"] for n in range(jobs)]) for i in range(count)}


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_archive_over_256_and_preview(lab, tmp_path):
    data = waves(262, 2)
    last = data["private-261"]
    last["jobs"][0][3] = "failed"
    last["mode"] = "arbitrary command must never escape"
    last["duration"] = 118
    first = data["private-0"]
    first["mode"] = "fusionopen-loopback"
    path = write(tmp_path / "trace.json", data)
    info = inference.save_replay("demo", "lab", path)
    assert info["waves"] == 262 and info["requests"] == 524
    sample = inference.plan("demo")["replay"]
    assert sample["wave_count"] == 262 and len(sample["waves"]) == 16
    assert sample["waves"][0]["number"] == 262
    doc = study.findings("demo")
    assert doc["cohorts"]["codex-tp8"]["requests"] == 520
    assert doc["cohorts"]["other"]["failed"] == 1 and doc["late_waves"] == 1
    assert doc["totals"]["decodes"] == 262 * 123
    assert doc["incident"]["wave"] == 262 and doc["totals"]["failed_ms"] == 120000
    assert sum(g["requests"] for g in doc["segments"]) == 524
    assert sum(g["failed"] for g in doc["segments"]) == 1
    assert not any(v in json.dumps(doc) for v in ("private-", "secret-", "never share", "arbitrary command"))
    assert study.verify("demo", path)["matched"]
    last["jobs"][0][2] += 1
    with pytest.raises(ValueError, match="reproduce"):
        study.verify("demo", write(path, data))


@pytest.mark.parametrize("slots", [0, False, 129])
def test_reject_invalid_slot_limit(slots):
    with pytest.raises(ValueError):
        replay.evaluate(waves(), slots)


def test_bounded_inputs(lab, tmp_path, monkeypatch):
    path = tmp_path / "trace.json"
    with pytest.raises(ValueError, match="1024"):
        replay.replay(write(path, waves(1025, 1)))
    monkeypatch.setattr(replay, "MAX_JOBS", 6)
    with pytest.raises(ValueError, match="6 jobs"):
        replay.replay(write(path, waves(4, 2)))
    with pytest.raises(ValueError, match="regular"):
        replay.replay(tmp_path)
    bad = waves(1, 1)
    bad["private-0"].update(duration=0, decodes=True)
    with pytest.raises(ValueError):
        replay.replay(write(path, bad))


def test_frozen_selection_unchanged_by_validation_outcomes():
    data = waves(12, 128)
    for w in list(data.values())[:8]:
        w["jobs"][0] = ["late", 0, 720, "failed"]
    base = replay.evaluate(data, 128)["study"]
    assert base["ordered"] and len(base["trials"]["holdout"]["burst"]["scenarios"]) == 24
    choice = base["trials"]["selected"]
    assert choice["deadline"] == 120 and choice["repeated"] is None
    assert choice["scenario"] is not None
    for w in list(data.values())[8:]:
        w["jobs"][0] = ["early", 0, 20, "failed"]
        w["jobs"][1] = ["answer", 0, 125, "answered"]
    other = replay.evaluate(data, 128)["study"]
    assert other["trials"]["calibration"] == base["trials"]["calibration"]
    assert other["trials"]["selected"]["scenario"] == choice["scenario"]
    assert other["trials"]["selected"]["deadline"] == 120
    assert other["trials"]["selected"]["repeated"] is False
    assert other["digest"] != base["digest"]


def test_reference_simulator_and_priority_probe():
    jobs = [8000, 12000, 7000, 11000]
    starts, end = study._launch(jobs, 4, 10, 5000)
    assert starts == [0, 10, 5000, 5010] and end == 16010
    study._check(jobs, 4, 10, starts, end, 5000)
    with pytest.raises(ValueError, match="launch"):
        study._check(jobs, 4, 10, [0, 10, 25, 5000], end, 5000)
    with pytest.raises(ValueError, match="completion"):
        study._check(jobs, 4, 10, starts, end-1, 5000)
    assert study._probe(starts, jobs, 4, 5000) == 0
    # First slot at 8s, second probe can reuse it one second later.
    assert study._probe(starts, jobs, 4, 6000) == 3000
    assert study._probe(starts, jobs, 4, 8100) == 1000
    assert study._burst([0, 500, 999, 1000, 1750]) == 3
    assert study._burst([0, 1000, 2000]) == 1


def test_no_qualified_trial_if_too_few_waves_or_bad_order():
    assert replay.evaluate(waves(11), 4)["study"]["trials"] is None
    data = waves()
    data["private-4"]["window"] = data["private-0"]["window"]
    report = replay.evaluate(data, 4)["study"]
    assert not report["ordered"]
    assert report["trials"]["selected"]["scenario"] is None
    assert report["findings"][-1]["verdict"] == "insufficient"
    assert replay.evaluate(waves(12, 1), 128)["study"]["trials"]["holdout"]["burst"] is None


def test_single_slot_and_zero_time_are_not_evidence_of_savings():
    data = waves(12, 1)
    for w in data.values():
        w["jobs"][0][2] = 0
    trial = replay.evaluate(data, 1)["study"]["trials"]
    assert trial["selected"]["scenario"] is None
    assert trial["holdout"]["burst"]["scenarios"][0]["throughput_pct"] is None


def test_project_binding_redaction_and_scope(lab, fo_home, tmp_path, monkeypatch):
    write(fo_home/"research.json", {"mode": "observe"})
    path = write(tmp_path / "sensitive.json", waves())
    inference.save_replay("demo", "lab", path, slots=4, follow=True)
    research.share("demo")
    def read(key):
        return companion.mcp_report(key, "usage")
    key = companion.issue("demo", "display", "mcp", ["usage"])["key"]
    assert "study" not in read(key)["research"]
    inference.configure("demo", share=True)
    visible = read(key)
    assert visible["research"]["study"]["totals"]["requests"] == 48
    assert all(k not in json.dumps(visible) for k in ("secret-", "private-", "never share me", "sensitive.json",
                                                     "study_key", "digest", "history", "worker-", str(tmp_path)))
    assert mcp_server.research_status("demo")["study"]["digest"]
    assert study.findings("other") is None
    research.share(None)
    assert "research" not in read(key)
    monkeypatch.setattr(config, "load", lambda: lab)
    lab.workers["lab"].model = "different"
    assert study.findings("demo") is None and source.refresh() == "route changed"
    assert inference.plan("demo")["replay"] is None


def test_watch_cli_and_no_replay_of_unchanged_file(lab, tmp_path, monkeypatch, capsys):
    path = write(tmp_path / "events.json", waves(2))
    main(["inference", "import", "demo", "lab", str(path), "--follow"])
    assert json.loads(capsys.readouterr().out)["requests"] == 8
    main(["research", "verify", "demo", str(path)])
    assert json.loads(capsys.readouterr().out)["matched"]
    main(["research", "findings", "demo"])
    assert json.loads(capsys.readouterr().out)["follow"]["state"] == "current"
    monkeypatch.setattr(replay, "read", lambda *a: pytest.fail("unexpected trace read"))
    assert source.refresh() == "current"
    main(["research", "unfollow", "demo"])
    assert json.loads(capsys.readouterr().out)["removed"]
    assert source.refresh() is None and "follow" not in study.findings("demo")


def test_follow_atomic_append_and_retention(lab, tmp_path):
    path = write(tmp_path / "events.json", waves(1))
    inference.save_replay("demo", "lab", path, follow=True)
    for n in range(2, 11):
        write(path, waves(n))
        assert source.refresh() == "current"
    report = study.findings("demo")
    assert report["totals"]["waves"] == 10 and len(report["history"]) == 8
    assert report["history"][-1]["totals"]["waves"] == 3
    inference.save_replay("demo", "lab", path)
    assert len(study.findings("demo")["history"]) == 8
    assert source.refresh() is None
    inference.clear("demo")
    assert study.findings("demo") is None
    with ledger.db() as db:
        assert not db.execute("select 1 from research_studies").fetchone()


@pytest.mark.parametrize("failure", ["rewrite", "truncate", "reorder", "partial", "unavailable", "unfinished"])
def test_follow_never_replaces_completed_history(lab, tmp_path, failure):
    path = write(tmp_path / "events.json", waves(3))
    inference.save_replay("demo", "lab", path, follow=True)
    old = study.findings("demo")["digest"]
    data = waves(4)
    if failure == "rewrite":
        data["private-1"]["jobs"][1][2] = 30
    if failure == "truncate":
        data = waves(1)
    if failure == "reorder":
        data = dict(reversed(list(data.items())))
    if failure == "unfinished":
        data["private-3"]["finished"] = False
    write(path, data)
    if failure == "unavailable":
        path.unlink()
    if failure == "partial":
        path.write_text('{"unfinished":', encoding="utf-8")
    assert source.refresh() in ("history changed", "incomplete or unavailable")
    assert study.findings("demo")["digest"] == old
    write(path, waves(4))
    assert source.refresh() == "current"
    assert study.findings("demo")["totals"]["waves"] == 4


def test_unfollow_during_load_wins(lab, tmp_path, monkeypatch):
    path = write(tmp_path / "events.json", waves(1))
    inference.save_replay("demo", "lab", path, follow=True)
    write(path, waves(2))
    read = source._load
    def race(row):
        result = read(row)
        source.unfollow("demo")
        return result
    monkeypatch.setattr(source, "_load", race)
    assert source.refresh() is None
    assert study.findings("demo")["totals"]["waves"] == 1


def test_file_replacement_during_calculation_is_rejected(lab, tmp_path, monkeypatch):
    path = write(tmp_path / "events.json", waves(1))
    inference.save_replay("demo", "lab", path, follow=True)
    write(path, waves(2))
    evaluate = replay.evaluate
    def race(data, slots):
        result = evaluate(data, slots)
        write(path, waves(4))
        return result
    monkeypatch.setattr(replay, "evaluate", race)
    assert source.refresh() == "file changing"
    assert study.findings("demo")["totals"]["waves"] == 1


def test_route_splits_compact_mcp_and_no_untrusted_labels(lab, tmp_path):
    data = waves(24, 16)
    for i in range(0, 24, 2):
        data[f"private-{i}"]["mode"] = "fusionopen-loopback"
    path = write(tmp_path / "events.json", data)
    inference.save_replay("demo", "lab", path, slots=16)
    result = study.findings("demo")
    assert set(result["route_trials"]) == {"codex-tp8", "loopback"}
    assert result["route_trials"]["loopback"]["holdout"]["burst"]["waves"] == 4
    compact = mcp_server.research_status("demo")["study"]
    assert compact["route_trials"]["codex-tp8"]["calibration_waves"] == 8
    assert compact["trials"]["holdout_waves"] == 8 and "segments" not in compact
    assert len(json.dumps(compact)) < len(json.dumps(result)) / 2


def test_rejects_mismatched_source_and_preserves_current_result(lab, tmp_path, monkeypatch):
    path = write(tmp_path / "one.json", waves(1))
    inference.save_replay("demo", "lab", path)
    original = source.pin
    checks = []
    def moved(path):
        checks.append(1)
        p, stamp = original(path)
        return p, stamp + str(len(checks))
    monkeypatch.setattr(source, "pin", moved)
    with pytest.raises(ValueError, match="changed"):
        inference.save_replay("demo", "lab", write(path, waves(2)), follow=True)
    assert study.findings("demo")["totals"]["waves"] == 1
    assert source.refresh() is None
