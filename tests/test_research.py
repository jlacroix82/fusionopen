import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from fusionopen import companion, config, ledger, mcp_server, research as r, research_lab as lab
from fusionopen.cli import main


def when(day=4, hour=16, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=ZoneInfo(r.ZONE)).timestamp()


def put(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def observer(fo_home, tmp_path, monkeypatch):
    root = tmp_path / ".local/share/advance-local-ai"
    root.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    state = SimpleNamespace(root=root, now=when(), off=set(), home=fo_home)
    monkeypatch.setattr(r, "time", SimpleNamespace(time=lambda: state.now))
    monkeypatch.setattr(lab, "_active", lambda unit: unit not in state.off)
    nodes = [f"worker-{n}" for n in range(8)]
    opts = dict(mode="observe", watchdog_unit="guard.service", production_unit="serve.service", protected=nodes[:4])
    put(fo_home / lab.OPTIONS, opts)
    state.options = opts
    state.nodes = nodes
    group = lambda ns: dict(model_id="private", restore_recipe=["never run me"], nodes=ns)
    state.inventory = dict(commissioned=True, head=dict(control_independent=True),
                           commissioning_evidence=dict.fromkeys(lab.EVIDENCE, "test"),
                           groups=dict(A=group(nodes[:4]), B=group(nodes[4:])))
    put(root / "inventory.json", state.inventory)
    state.policy = dict(timezone=r.ZONE, start_hour=16, end_hour=8, automatic_candidate_promotion=False,
                        rtx5090_automatic_allocation=False, restore_reserve_minutes=45,
                        max_experiment_minutes=180, max_download_gib=20, max_nightly_download_gib=40,
                        minimum_free_disk_percent=15)
    put(root / "policy.json", state.policy)
    put(root / "queue.json", dict(candidates=[dict(id="ranked", score=dict(total=88), notes="private")]))
    with closing(sqlite3.connect(root / "lab.sqlite")) as db, db:
        db.executescript("""
          create table control(id integer, mode text,generation integer,blocked integer,until_time real);
          insert into control values (1,'running',8,0,null);
          create table jobs(state text);
          insert into jobs values ('retained');
        """)
    state.health = dict(observed=state.now, generation=8, restorable=True, nodes={
        n: dict(owner="production" if i < 4 else "free", healthy=True, free_gib=8, disk_percent=15)
        for i, n in enumerate(nodes)})
    put(fo_home / "research-health.json", state.health)
    return state


def cost(key="test", score=89, minutes=60, gib=1):
    return r.propose(key, "private idea", "private metric", minutes, gib, score)


def sample(o, delta=0):
    o.now += delta
    o.health["observed"] = o.now
    put(o.home / "research-health.json", o.health)
    r.tick()
    return r.status()


def test_opt_in_only(fo_home, monkeypatch):
    monkeypatch.setattr(lab, "observe", lambda *a: pytest.fail("unexpected lab access"))
    r.tick()
    assert mcp_server.research_status() == dict(mode="off", decision="Observation disabled", dispatch=False)


def test_no_command_or_probe_injection(monkeypatch):
    monkeypatch.setattr(lab.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected subprocess"))
    for name in ("--help.service", "bad;rm.service", "/tmp/unit.service", None, "wild*.service"):
        assert lab._active(name) is False


def test_paused_protected_and_read_only(observer, capsys):
    o = observer
    put(o.home / lab.OPTIONS, o.options | dict(protected=o.nodes))
    with closing(sqlite3.connect(o.root / "lab.sqlite")) as db, db:
        db.execute("update control set mode='paused'")
    before = {f.name: f.read_bytes() for f in o.root.iterdir()}
    cost()
    main(["research", "observe"])
    report = json.loads(capsys.readouterr().out)
    assert report["controller"] == "paused" and report["protected"] == 8 and not report["spare"]
    assert len(report["holds"]) == 2 and report["outcomes"]["retained"] == 1
    assert report["reservations"] == 0 and report["dispatch"] is False
    assert [p["id"] for p in report["backlog"]] == ["test", "ranked"]
    assert "private" not in json.dumps(report)
    assert before == {f.name: f.read_bytes() for f in o.root.iterdir()}
    with ledger.db() as db:
        assert not db.execute("select 1 from jobs").fetchone()


@pytest.mark.parametrize("failure", ["overlap", "missing", "stale", "owner", "space", "percent", "watchdog",
                                     "production", "unsafe", "recover", "queue", "inventory", "generation"])
def test_fail_closed(observer, failure):
    o = observer
    if failure == "overlap":
        o.inventory["groups"]["B"]["nodes"][0] = o.nodes[0]
        put(o.root / "inventory.json", o.inventory)
    elif failure == "missing":
        (o.root / "lab.sqlite").unlink()
    elif failure == "stale":
        o.now += 121
    elif failure in ("space", "percent", "owner"):
        o.health["nodes"][o.nodes[6]].update(dict(space={"free_gib": 7}, percent={"disk_percent": 14},
                                                owner={"owner": "busy"})[failure])
    elif failure == "generation":
        o.health["generation"] = 7
    elif failure == "watchdog":
        o.off.add("guard.service")
    elif failure == "production":
        o.off.add("serve.service")
    elif failure == "unsafe":
        put(o.root / "policy.json", o.policy | dict(automatic_candidate_promotion=True))
    elif failure == "recover":
        with closing(sqlite3.connect(o.root / "lab.sqlite")) as db, db:
            db.execute("insert into jobs values ('recovery_required')")
    else:
        put(o.root / (failure + ".json"), {})
    put(o.home / "research-health.json", o.health)
    cost()
    r.tick()
    assert r.status()["holds"] and not r.status()["reservations"]


def test_atomic_one_slot_and_interruption(observer):
    assert cost()["added"] and not cost()["added"]
    with pytest.raises(ValueError):
        cost(minutes=61)
    with pytest.raises(ValueError):
        cost("other", gib=21)
    cost("other", score=45)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: r.tick(), range(4)))
    assert r.status()["reservations"] == 1 and r.status()["history"][0]["id"] == "test"
    observer.off.add("guard.service")
    result = sample(observer, 60)
    assert result["history"][0]["state"] == "suspended" and result["node_minutes"] == 240
    observer.off.clear()
    assert sample(observer, 60)["expires"]
    r.withdraw("other")
    assert r.status()["expires"] is None
    assert not sample(observer, 60)["expires"]


def test_watch_gap_and_stale_display(observer):
    cost()
    assert sample(observer)["expires"]
    observer.now += 181
    assert r.status()["decision"] == "Observation stale" and not r.status()["expires"]
    assert sample(observer)["history"][0]["state"] == "suspended"


def test_early_cutoff_and_daylight_saving(observer):
    for d, hours in ((date(2026, 3, 7), 15), (date(2026, 10, 31), 17)):
        w = r._times(d)
        assert (w["end"] - w["start"]) / 3600 == hours
        assert w["report_at"] == w["end"] + 600
    observer.now = when(5, 6, 1)
    cost()
    result = sample(observer)
    assert result["window"]["cutoff"] == when(5, 7) and not result["expires"]
    put(observer.root / "policy.json", observer.policy | dict(restore_reserve_minutes=120))
    assert sample(observer, 60)["decision"] == "Restore window"


def test_stricter_limits_and_screened_items_never_scheduled(observer):
    put(observer.root / "policy.json", observer.policy | dict(max_experiment_minutes=10,
                                                              max_nightly_download_gib=8))
    cost("long")
    cost("expensive", gib=8, minutes=1)
    cost("extra", gib=1, minutes=1)
    result = sample(observer)
    assert result["download_gib"] == 8 and result["node_minutes"] == 4
    result = sample(observer, 60)
    assert not result["expires"] and result["history"][0]["state"] == "expired"
    assert result["decision"].startswith("No proposal")
    assert result["reservations"] == 1


def test_companion_scope_and_redaction(observer):
    config.save_projects({p: config.Project(p, observer.home, workers=[]) for p in ("one", "two")})
    def phone(project, scopes):
        return companion.login(companion.issue(project, "phone", "browser", scopes)["key"])[0]
    yes, no, other = phone("one", ["usage"]), phone("one", []), phone("two", ["usage"])
    cost("secret-id")
    sample(observer)
    assert "research" not in companion.read(yes)["usage"]
    r.share("one")
    assert "usage" not in companion.read(no)
    assert "research" not in companion.read(other)["usage"]
    data = companion.read(yes)["usage"]["research"]
    assert data["reservations"] == 1
    assert r.detail("secret-id")["metric"] == "private metric"
    r.share(None)
    assert "research" not in companion.read(yes)["usage"]
    assert all(k not in json.dumps(data) for k in ("worker-", "secret-id", "ranked", "private", ".service"))


def test_morning_delivery_and_no_backfill(observer):
    sample(observer)
    observer.now = when(5, 8, 9)
    assert not sample(observer)["reports"]
    first = sample(observer, 60)["reports"]
    assert len(first) == 1 and not first[0]["complete"] and not first[0]["qualified"]
    observer.now = when(8, 9)
    assert sample(observer)["reports"] == first


def test_three_complete_nights_still_never_enable_dispatch(observer):
    with ledger.db(write=True) as db:
        for day in (4, 5, 6, 7):
            w = r._window(when(day))
            for ts in range(int(w["start"]), int(w["end"]), 150):
                r._sample(db, dict(holds=["held"] if day == 7 else [], screened=3, proposed=0), w, ts)
            r._finalize(db, w["report_at"])
    observer.now = when(8, 9)
    result = sample(observer)
    assert len(result["reports"]) == 4 and result["qualified"] == 3
    assert not result["dispatch"] and result["mode"] == "observe"


def test_nightly_node_limit_and_reduced_download_limit(observer):
    for n in range(4):
        cost(f"p{n}", minutes=180 if n < 2 else 120, gib=1)
    first = sample(observer)
    assert first["node_minutes"] == 720
    for _ in range(2):
        with ledger.db(write=True) as db:
            db.execute("update research_reservations set expires=? where state='shadow'", (observer.now,))
        sample(observer, 60)
    assert r.status()["node_minutes"] == 1920
    with ledger.db(write=True) as db:
        db.execute("update research_reservations set expires=? where state='shadow'", (observer.now,))
    assert not sample(observer, 60)["expires"]
    assert r.status()["reservations"] == 3


def test_budget_drift_suspends(observer):
    cost(gib=15)
    assert sample(observer)["expires"]
    put(observer.root / "policy.json", observer.policy | dict(max_download_gib=10))
    result = sample(observer, 60)
    assert "Budget changed" in result["holds"]
    assert result["history"][0]["state"] == "suspended"


def test_hourly_coverage_and_recovered_alerts(observer):
    observer.off.add("guard.service")
    sample(observer)
    observer.off.clear()
    result = sample(observer, 3600)
    monitor = result["monitor"]
    assert monitor["hours"][0]["blocked"] == 1 and monitor["hours"][1]["samples"] == 1
    assert monitor["gap"] and monitor["partial"]
    assert monitor["cleared"] == ["Independent watchdog unavailable"]
    observer.now = when(5, 8, 10)
    sealed = sample(observer)["reports"][0]
    assert not sealed["qualified"] and sealed["timeline"] == monitor["hours"]
    assert "hours" not in sealed and not sealed["complete"]


def test_upgrade_never_fabricates_earlier_samples(observer):
    w = r._window(observer.now)
    legacy = dict(first=observer.now-200, last=observer.now-20, samples=5, blocked=5,
                  holds=["Earlier hold"], gap=False, screened=1, proposed=2)
    with ledger.db(write=True) as db:
        db.execute("insert into research_nights(night,summary) values(?,?)", (w["night"], json.dumps(legacy)))
    monitor = sample(observer)["monitor"]
    assert monitor["samples"] == 6 and monitor["earlier"] == 5
    assert sum(h["samples"] for h in monitor["hours"]) == 1


def test_repeated_hour_has_two_buckets_and_missing_hour_is_absent():
    for d, hours in ((date(2026, 3, 7), 15), (date(2026, 10, 31), 17)):
        w = r._times(d)
        report = r._monitor(dict(samples=1, blocked=1, gap=False, first=w["start"], last=w["start"]), w)
        assert len({row["start"] for row in report["hours"]}) == hours


def test_duplicate_ownership_fields_fail_closed(observer):
    (observer.home / lab.OPTIONS).write_text('{"mode":"observe","mode":"observe"}')
    result = sample(observer)
    assert "Invalid observer configuration" in result["holds"]
    assert not result["watchdog"]
