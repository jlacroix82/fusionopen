import json
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from fusionopen import (briefing, config, coordinator as queue, dashboard, director, engine,
                        ledger, mcp_server, objectives)
from fusionopen.adapters.base import Result
from fusionopen.cli import main
from .conftest import write_config


def task(name="Steering", files=None):
    return {"step": name, "verify": "Check drag and response time", "files": files or ["app.txt"]}


def choice(action="continue", *tasks):
    return {"action": action, "assessment": "Compare steering response with the prior trial",
            "priorities": list(tasks) or ([task()] if action == "continue" else [])}


@pytest.fixture
def lab(fo_home, repo, fake_agents, monkeypatch):
    write_config(fo_home, {
        "edit": {"type": "cli", "command": fake_agents["edit"] + ["{prompt}"]},
        "secret": {"type": "cli", "command": fake_agents["secret"] + ["{prompt}"]},
        "director": {"type": "api", "provider": "local", "model": "test-model"},
    })
    project_check = ("import json; print('private log line'); "
                     "print('FO_EVIDENCE '+json.dumps(dict(edits=open('app.txt').read().count('edited'))))")
    main(["project", "add", str(repo), "--name", "demo", "--auto-merge",
          "--test", f'"{sys.executable}" -c "{project_check}"'])
    original = engine.run_worker
    replies, prompts = [], []

    def call(cfg, worker, prompt, path, readonly=False):
        if worker.name != "director":
            return original(cfg, worker, prompt, path, readonly=readonly)
        assert readonly and not list(path.iterdir())
        prompts.append(prompt)
        response = replies.pop(0)
        if callable(response):
            response = response()
        return Result(worker.name, True, json.dumps(response))
    monkeypatch.setattr(engine, "run_worker", call)
    return replies, prompts


def draft(**kw):
    params = dict(goal="Improve racing", project="demo", criteria="Better steering", lead="edit",
                  planner="director", request_key="test", budget=2)
    return mcp_server.draft_director(**(params | kw))["id"]


def launch(**kw):
    oid = draft()
    objectives.start(oid, followup_files=["app.txt"], **kw)
    return oid


def run():
    job = queue.claim()
    assert job and job["lane"] == "batch"
    return queue.perform(job)


def test_director_replans_from_verified_evidence(lab, repo):
    replies, prompts = lab
    replies.extend([choice("continue", task(), task("Add jumps")),
                    choice("continue", task("Tune drag")), choice("finish")])
    oid = draft()
    assert draft() == oid and not queue.claim()
    with ThreadPoolExecutor(max_workers=2) as pool:
        def start(_):
            try:
                return objectives.start(oid, followup_files=["app.txt"])
            except ValueError:
                return None
        assert sum(bool(x) for x in pool.map(start, range(2))) == 1
    assert run().status == "answered"
    first = run()
    assert draft() == oid
    assert first.status == "checkpoint"
    assert "private log line" not in prompts[-1] and '"edits": 1' in prompts[-1]
    assert queue.get(first.run_id)["task"] == "Steering"
    last = run()
    assert last.status == "ready" and not queue.claim()
    assert queue.get(last.run_id)["task"] == "Tune drag"
    assert '"edits": 1' in prompts[-1] and '"edits": 2' in prompts[-1]
    reviews = mcp_server.director_report(oid)["reviews"]
    assert [r["disposition"] for r in reviews] == ["assigned", "assigned", "director finished"]
    assert reviews[-1]["revision"] == queue.get(last.run_id)["revision"]
    assert "Tune drag" in objectives.handoff(oid)["STATE.md"]
    assert dashboard.state()["objectives"][0]["direction"]["action"] == "finish"
    assert briefing.report()["directors"][0]["objective"] == oid
    assert (repo / "app.txt").read_text() == "hello\n"
    engine.accept(config.load(), last.run_id)
    assert (repo / "app.txt").read_text().count("edited") == 2
    assert not queue.claim()
    with pytest.raises(ValueError):
        objectives.propose(oid, "start again")


def test_director_regression_restores_checkpoint(lab):
    lab[0].extend([choice(), choice("continue", task("Risky change")), choice("reject")])
    oid = launch()
    run()
    prior = run()
    regression = run()
    assert regression.status == "held" and not queue.claim()
    assert queue.get(prior.run_id)["status"] == "ready"
    assert director.report(oid)["state"] == "review"
    assert objectives.listing()[0]["steps"] == ["Steering"]
    with pytest.raises(RuntimeError):
        engine.accept(config.load(), regression.run_id, force=True)
    engine.accept(config.load(), prior.run_id)


@pytest.mark.parametrize("bad", [
    {"action": "finish", "assessment": "ok", "priorities": [], "merge": True},
    choice("continue", task("Edit", ["other.txt"])), choice("continue", task(), task("steering")),
    choice("continue", task("Edit", ["../escape"])), choice("continue", task(), task("Also", [".env"])),
    choice("deploy"), {"step": "outside"}, [], None])
def test_refuse_bad_decisions(bad):
    with pytest.raises(ValueError):
        director.parse(json.dumps(bad), ["app.txt"], [])
    with pytest.raises(ValueError):
        director.parse('{"action":"finish","action":"hold","priorities":[],"assessment":"ok"}', [], [])


@pytest.mark.parametrize("how", ["pause", "deadline", "bad", "route"])
def test_interrupt_director_before_new_assignment(lab, how):
    oid = launch()

    def change():
        if how == "pause":
            objectives.pause(oid, True)
        elif how == "deadline":
            with ledger.db(write=True) as db:
                db.execute("update continuations set deadline=0")
        elif how == "route":
            projects = config.load().projects
            projects["demo"].workers = ["edit", "director"]
            config.save_projects(projects)
        else:
            return choice("continue", task("Outside", ["bad"]))
        return choice()
    lab[0].append(change)
    run()
    assert director.report(oid)["state"] == "attention"
    assert not queue.claim() and not objectives.listing()[0]["steps"]


def test_expired_opening_and_time_limited_child(lab):
    oid = launch()
    with ledger.db(write=True) as db:
        db.execute("update continuations set deadline=0")
    assert not queue.claim()
    assert director.report(oid)["state"] == "draft"
    objectives.start(oid, followup_files=["app.txt"])
    lab[0].extend([choice(), choice("continue", task("Adjust"))])
    run()
    first = run()
    with ledger.db(write=True) as db:
        db.execute("update continuations set deadline=0")
    assert not queue.claim() and queue.get(first.run_id)["status"] == "ready"
    assert objectives.listing()[0]["steps"] == ["Steering"]


def test_owner_grants_and_budget(lab):
    with pytest.raises(ValueError):
        draft(planner="edit")
    with pytest.raises(ValueError):
        draft(planner="secret")
    with pytest.raises(ValueError):
        draft(budget=11)
    oid = draft(budget=1)
    for files in [None, [".env"], ["**"]]:
        with pytest.raises(ValueError):
            objectives.start(oid, followup_files=files)
    with pytest.raises(ValueError):
        objectives.start(oid, followup_files=["app.txt"], visual=True)
    objectives.start(oid, followup_files=["app.txt"])
    lab[0].extend([choice(), choice("continue", task("Extra step"))])
    run()
    assert run().status == "ready" and not queue.claim()
    assert director.report(oid)["reviews"][-1]["disposition"] == "step limit"


def test_observation_cannot_start_edits(lab, repo, monkeypatch):
    import io
    lab[0].append(choice())
    oid = draft()
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"fps":59,"version":"preview"}'))
    main(["objective", "observe", oid, "--followup-file", "app.txt"])
    assert run().status == "answered"
    assert '"fps": 59' in lab[1][0]
    assert not queue.claim()
    assert director.report(oid)["state"] == "observed"
    assert objectives.listing()[0]["steps"] == []
    assert (repo / "app.txt").read_text() == "hello\n"
    with pytest.raises(ValueError):
        objectives.start(oid, followup_files=["app.txt"])


def test_first_edit_outside_approved_paths_stops_before_checks(lab):
    oid = draft(lead="secret")
    lab[0].append(choice())
    objectives.start(oid, followup_files=["app.txt"])
    run()
    held = run()
    assert held.status == "held" and not ledger.get_run(held.run_id)["checks"] and not queue.claim()
    assert director.report(oid)["state"] == "attention"


def test_frame_must_come_from_check_and_stay_local(lab, fo_home, monkeypatch):
    from fusionopen import loopback
    import yaml
    path = fo_home / "config.yaml"
    data = yaml.safe_load(path.read_text())
    data["providers"]["local"]["kind"] = "loopback"
    path.write_text(yaml.safe_dump(data))
    cfg = config.load()
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
    cfg.projects["demo"].test = (
        f'"{sys.executable}" -c "import os,base64; '
        f'''open(os.environ['FUSIONOPEN_FRAME'],'wb').write(base64.b64decode('{png}'))"''')
    config.save_projects(cfg.projects)
    delivered = []

    def capture(prov, url, *, body, timeout):
        delivered.append(body["messages"][-1]["content"][1]["image_url"]["url"])
        return {"choices": [{"message": {"content": json.dumps(choice("finish"))}}]}
    monkeypatch.setattr(loopback, "fetch", capture)
    lab[0].append(choice())
    oid = launch(visual=True)
    run()
    assert run().status == "ready"
    assert delivered == ["data:image/png;base64," + png]
    report = director.report(oid)
    assert "frame_sha256" in report["reviews"][-1]["evidence"]
    assert png not in json.dumps(report)
