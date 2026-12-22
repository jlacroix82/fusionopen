"""End-to-end checked examples, playback sensitivity, binding and control boundaries."""
import json
import time

import pytest

from fusionopen import (companion, config, inference, learning, ledger, mcp_server, quality,
                        research, research_source, research_study, research_timing)
from fusionopen.cli import main
from fusionopen.inference_replay import evaluate
from .test_evidence import bundle, load, write
from .test_inference import lab
from .test_race_evidence import race
from .test_research_study import waves


@pytest.fixture
def linked(bundle, lab):
    report = quality.scan("lab", limits={"score": {"min": 15}})
    learning.link("demo", "lab", report["id"], follow=True)
    return report


def test_learning_workflow(linked, capsys):
    main(["learn", "recall", "demo", "--metric", "score"])
    doc = json.loads(capsys.readouterr().out)
    assert doc["comparable"] == doc["passed"] == 2 and not doc["agents"]
    assert doc["per_node_hour"] is None and doc["recent"][0]["improved"] == ["score"]
    assert mcp_server.research_status("demo")["learning"]["lessons"][0]["latest"] == 20
    main(["learn", "record", "demo", "1", "2", "lab", "--node-seconds", "7200", "--decision", "accept"])
    assert json.loads(capsys.readouterr().out)["eligible"]
    summary = learning.recall("demo")
    assert summary["per_node_hour"] == .5 and summary["agents"][0]["model"] == "v1"
    with pytest.raises(ValueError, match="already reviewed"):
        learning.record("demo", 1, 2, "editor", 300, "reject")
    assert learning.follow_once() == "current"
    assert learning.unlink("demo")["removed"] and learning.follow_once() is None
    with pytest.raises(ValueError, match="learning link"):
        learning.recall("demo")
    assert not learning.unlink("demo")["removed"]


def test_failed_gate_regression_and_cost(bundle, lab):
    for ceiling in (1, 5):
        q = quality.scan("lab", limits={"score": {"min": 15}, "cost": {"max": ceiling}})
        result = learning.link("demo", "lab", q["id"])
        assert result["regressions"] == 1 and result["recent"][0]["regressed"] == ["cost"]
        assert not result["recent"][0]["eligible"]
        with pytest.raises(ValueError, match="hold the candidate"):
            learning.record("demo", 1, 2, "lab", 300, "accept")
        for arg in (0, -2, True, 0.5):
            with pytest.raises(ValueError, match="node-seconds"):
                learning.record("demo", 1, 2, "lab", arg, "reject")
        with pytest.raises(ValueError, match="allowed project"):
            learning.record("demo", 1, 2, "secret", 300, "reject")
        learning.record("demo", 1, 2, "editor", 300, "reject")
        doc = learning.recall("demo")
        assert doc["reviewed"] == 1 and doc["node_seconds"] == 300 and doc["per_node_hour"] == 0


def test_monitor_check_during_verification(linked, monkeypatch):
    verify = learning._verified

    def checked(src, row):
        result = verify(src, row)
        # Reproduce a periodic poll while an expensive artifact check is in flight.
        with ledger.db(write=True) as db:
            db.execute("update learning_projects set checked=0 where project='demo'")
        assert learning.follow_once() == "current"
        return result

    prior = learning.context("demo")[0]
    monkeypatch.setattr(learning, "_verified", checked)
    assert len(learning.dataset("demo")["examples"]) == 2
    assert learning.record("demo", 1, 2, "lab", 300, "accept")["eligible"]
    assert learning.link("demo", "lab", linked["id"], previous=prior, follow=True)["reviewed"] == 1


@pytest.mark.parametrize("change", ["shared=1", "state='review required'", "updated=updated+1", "follow=0"])
def test_changed_link_still_blocks_review(linked, monkeypatch, change):
    verify = learning._verified

    def changed(src, row):
        result = verify(src, row)
        with ledger.db(write=True) as db:
            db.execute(f"update learning_projects set {change}, checked=0 where project='demo'")
        return result

    monkeypatch.setattr(learning, "_verified", changed)
    with pytest.raises(ValueError, match="context changed"):
        learning.record("demo", 1, 2, "lab", 300, "accept")
    assert learning.recall("demo")["reviewed"] == 0


def test_relink_does_not_restore_removed_link(linked, monkeypatch):
    analyze = learning._analyze

    def unlinked(src, report):
        result = analyze(src, report)
        assert learning.unlink("demo")["removed"]
        return result

    monkeypatch.setattr(learning, "_analyze", unlinked)
    with pytest.raises(ValueError, match="link changed during verification"):
        learning.link("demo", "lab", linked["id"], follow=True)
    assert learning.follow_once() is None


def test_evaluator_examples_and_drift(bundle, lab, capsys):
    rid = quality.scan("lab", limits={"cost": {"max": 1}})["id"]
    main(["learn", "link", "demo", "lab", rid])
    capsys.readouterr()
    main(["learn", "dataset", "demo"])
    data = json.loads(capsys.readouterr().out)
    assert not data["one_class"] and not data["training"]
    assert [(r["label"],r["split"]) for r in data["examples"]] == [("within_limits","train"),("hold","test")]
    assert not any(key in json.dumps(data) for key in ("sha256", "prompt", str(bundle), "worker"))
    (bundle/"builds/2/artifact").write_bytes(b"changed")
    with pytest.raises(ValueError):
        learning.dataset("demo")
    with pytest.raises(ValueError):
        learning.record("demo", 1, 2, "lab", 300, "reject")
    with pytest.raises(ValueError):
        learning.refresh("demo")
    assert learning.recall("demo")["report"] == rid


def test_scope_and_sharing(linked, fo_home, tmp_path, lab, monkeypatch):
    write(fo_home/"research.json", {"mode":"observe"})
    path = tmp_path/"trace.json"
    write(path, waves())
    inference.save_replay("demo","lab",path,slots=4)
    research.share("demo")
    key = companion.issue("demo","mobile","mcp",["usage"])["key"]
    def public():
        return companion.mcp_report(key,"usage")["research"]
    inference.configure("demo", share=True)
    assert "learning" not in public()
    learning.link("demo","lab",linked["id"],share=True)
    doc = public()["learning"]
    assert doc["passed"] == 2
    assert not set(doc).intersection({"report","experiment","agents","lessons","project","recent","digest"})
    assert "learning" not in research.status("other")
    monkeypatch.setattr(config, "load", lambda: lab)
    lab.workers["lab"].model = "changed"
    assert "learning" not in public()
    lab.projects["demo"].path = tmp_path/"new"
    assert "learning" not in research.status("demo")


def test_night_frozen_and_no_synthetic_gain(linked):
    t = time.time()
    with ledger.db(write=True) as db:
        learning.morning(db,"night",t-60,t+60)
    learning.record("demo",1,2,"lab",7200,"accept")
    with ledger.db(write=True) as db:
        learning.morning(db,"night",t-60,t+60)
        learning.morning(db,"other",t-60,t+60)
    current, previous = learning.recall("demo")["mornings"]
    assert current["accepted"] == 1 and current["per_node_hour"] == .5
    assert previous["per_node_hour"] is None and previous["reviewed"] == 0


def test_follow_same_rules_and_block_drift(linked, bundle):
    # Add a new artifact while keeping the first two unchanged.
    idx = load(bundle/"experiment.json")
    p = bundle/"builds/3"
    sha = write(p/"artifact",b"third")
    before = load(bundle/"builds/2/measurements.json")
    before.update(build=3,sha256=sha,frames=[])
    measures = write(p/"measurements.json",before)
    idx["builds"].append(dict(idx["builds"][1],build=3,sha256=sha,measurements_sha256=measures))
    write(bundle/"experiment.json",idx)
    q = quality.scan("lab",reuse=linked["id"])
    assert q["checked"] == 3
    assert learning.follow_once() == "updated"
    assert learning.recall("demo")["report"] == q["id"]
    assert learning.follow_once() == "current"
    quality.scan("lab",limits={"score":{"min":20}})
    assert learning.follow_once() == "review required"
    assert learning.recall("demo")["report"] == q["id"]
    with ledger.db(write=True) as db:
        db.execute("update learning_projects set data='{}'")
    with pytest.raises(ValueError,match="snapshot changed"):
        learning.recall("demo")


def test_race_recalibration_and_no_single_class_training(race, lab):
    rid = quality.scan("race",limits={"bank_advantage_points":{"min":11000}})["id"]
    summary = learning.link("demo","race",rid)
    assert summary["calibration"][2] == {"courses":4,"comparisons":70,"mean_error":0}
    assert summary["passed"] == 0 and learning.dataset("demo")["one_class"]
    with pytest.raises(ValueError):
        learning.tournament("demo",10,[10],[1,2,3,4])


def test_tournament_protects_incumbent(monkeypatch):
    rules={"bank_advantage_points":{"min":10000,"match":{}},"time":{"max":16,"match":{}}}
    values=[(9500,15),(13500,17),(12000,16),(11100,14),(10800,12)]
    scores={str(n):[v]*8 for n,(v,_) in enumerate(values,1)}
    rows=[]
    for n,(v,t) in enumerate(values,1):
        metrics={learning.BANK:{"value":v},"time":{"value":t}}
        rows.append(dict(build=n,sha256=str(n),metrics=metrics,failures=quality.failures(rules,metrics)))
    report=dict(experiment="fixture",rules=rules,builds=rows)
    checks = iter(range(8))
    monkeypatch.setattr(learning, "context", lambda name: ({"checked": next(checks), "report": "same"},
                                                            report, dict(courses=scores)))
    monkeypatch.setattr(learning.evidence,"source",lambda n:None)
    monkeypatch.setattr(learning,"_verified",lambda src,r:True)
    monkeypatch.setattr(learning,"_courses",lambda src,r:scores[str(r["build"])])
    result=learning.tournament("demo",1,[2,3,4,5],[1,3,5,7])
    assert result["recommended"]==4 and not result["promotion"]
    assert result["screen"]["finalists"]==[2,3,4]
    assert learning.tournament("demo",1,[2,3],[1,3,5,7])["recommended"]==1


@pytest.mark.parametrize("bad",[[1,1,2,3],[0,2,3,4],[1,True,3,4],[1,2,3],[1,2,3,9]])
def test_invalid_screen(bad):
    with pytest.raises(ValueError):
        learning.screen(bad,[dict(build=1,points=[1]*4)])


def test_partial_screen_is_never_a_gate(capsys):
    sample=[dict(build=i,points=[10000+i*1000]*4) for i in range(1,6)]
    main(["learn","screen",json.dumps(sample),"--courses","2","4","6","8"])
    result=json.loads(capsys.readouterr().out)
    assert result["finalists"]==[5,4,3] and not result["approved"] and not result["dispatch"]
    with pytest.raises(ValueError):
        learning.screen([1,2,3,4],sample+sample)


def test_legacy_verification_and_watcher_upgrade(lab, tmp_path):
    data=waves()
    path=tmp_path/"old.json"
    write(path,data)
    inference.save_replay("demo","lab",path,slots=4,follow=True)
    with ledger.db(write=True) as db:
        r=db.execute("select * from research_sources").fetchone()
        db.execute("delete from research_studies")
        research_source.save(db,"demo",r["binding"],"lab",r["route"],evaluate(data,4,version=1),0)
    assert research_study.verify("demo",path)["matched"]
    assert research_source.refresh()=="current"
    info=research_study.findings("demo")
    assert info["version"]==2 and len(info["history"])==2
    assert research_source.refresh()=="current" and research_study.verify("demo",path)["matched"]


def test_claim_offsets_and_malformed_telemetry():
    data=waves(12,4)
    for entry in data.values():
        for j,job in enumerate(entry["jobs"]):
            job[1]=j*15
            job[2]+=j*15
        entry["h"]=[[10,2,1,3,0,0,45],[60,3,1,0,0,0,40]]
    doc=evaluate(data,4)["study"]
    holdout=doc["trials"]["holdout"]
    assert holdout["recorded"]["waits"]["1"]==0 and holdout["burst"]["waits"]["1"]>0
    assert holdout["recorded"]["span_ms"]==45000 and "90" in holdout["recorded"]["waits"]
    assert doc["trials"]["selected"]["recorded_repeated"] is False
    assert doc["findings"][-1]["verdict"]=="hold"
    assert research_timing.samples({"h":[["sensitive"]*7]},0)==[]
    assert research_timing.samples({"h":[[0]*6+[101]]},0)==[]
    assert research_timing.samples({"h":[[2]*7,[1]*7]},0)==[]
    data["private-0"]["jobs"][3][1]+=1
    data["private-0"]["jobs"][3][2]+=1
    assert evaluate(data,4)["study"]["digest"]!=doc["digest"]


def test_adaptive_coverage_and_cache_guard():
    wave=dict(telemetry=[(0,0,1,5,10),(1000,0,0,8,93)],
              offsets=[0,0,100,200],jobs=[(5000,True)]*4)
    out=research_timing.simulate([wave],4)
    assert out["incomplete"]==1 and out["paired"]==0 and "throughput_pct" not in out
    wave["telemetry"].extend([(n*1000,0,0,8,30) for n in range(2,6)])
    out=research_timing.simulate([wave],4)
    assert out["paired"]==1 and out["reference_peak"]==4 and out["adaptive_peak"]==2
    assert out["throughput_pct"]<0


def test_review_context_is_local_and_bound(linked, lab):
    project, worker = lab.projects["demo"], lab.workers["lab"]
    memory = learning.review_context(lab, project, worker, "lab")
    assert memory["recent"][0]["deltas"] == {"score": 5}
    assert set(memory) == {"comparable","passed","lessons","recent"}
    assert learning.review_context(lab, project, worker, "other") is None
    assert learning.review_context(lab, lab.projects["other"], worker) is None
    for name in ("editor", "api", "secret"):
        assert learning.review_context(lab, project, lab.workers[name]) is None


def test_attribution_is_explicit_and_bound(linked, lab):
    with pytest.raises(ValueError):
        learning.record("demo", 2, 1, "lab", 30, "accept")
    with pytest.raises(ValueError):
        learning.record("demo", 1, 2, "lab", 30, "automatic")
    with pytest.raises(ValueError):
        learning.recall("demo", "private")
    assert learning.recall("demo")["reviewed"] == 0


def test_different_claim_offsets_change_the_realistic_result():
    durations = [5000, 4000, 3000, 2000]
    offsets = [0, 600, 3500, 5000]
    starts, finish = research_study._launch(durations, 3, 50, 2000, offsets)
    assert starts == [0, 2000, 3500, 5000] and finish == 7000
    research_study._check(durations, 3, 50, starts, finish, 2000, offsets)
    with pytest.raises(ValueError, match="launch"):
        research_study._check(durations, 3, 50, [0, 2000, 3000, 5000], finish, 2000, offsets)
