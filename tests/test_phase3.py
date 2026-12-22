import datetime as dt
import http.client
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from fusionopen import dashboard, ledger, schedule
from fusionopen.cli import main

from .conftest import write_config


def cli(cmd):
    return {"type": "cli", "command": cmd + ["{prompt}"], "tier": "strong", "enabled": True}


@pytest.mark.parametrize("expr,when,hit", [
    ("0 2 * * *", dt.datetime(2026, 12, 8, 2, 0), True),
    ("0 2 * * *", dt.datetime(2026, 12, 8, 3, 0), False),
    ("*/15 * * * *", dt.datetime(2026, 12, 8, 9, 45), True),
    ("30 9 * * 1-5", dt.datetime(2026, 12, 7, 9, 30), True),   # Monday
    ("30 9 * * 1-5", dt.datetime(2026, 12, 6, 9, 30), False),  # Sunday
    ("0 0 * * 0", dt.datetime(2026, 12, 6, 0, 0), True),       # Sunday as 0
    ("0 0 * * 7", dt.datetime(2026, 12, 6, 0, 0), True),       # Sunday as 7
    ("0 8 1,15 * *", dt.datetime(2026, 12, 15, 8, 0), True),
])
def test_cron(expr, when, hit):
    assert schedule.matches(expr, when) is hit


def test_bad_cron_rejected():
    for bad in ("* * * *", "61 * * * *", "* 25 * * *"):
        with pytest.raises(ValueError):
            schedule.parse_cron(bad)


def test_scheduler_runs_due_item_into_inbox(fo_home, fake_agents, repo):
    write_config(fo_home, {"w": cli(fake_agents["edit"])},
                 rules=[{"when": {"kind": "code"}, "workers": ["w"]}])
    main(["project", "add", str(repo), "--name", "demo"])
    item = schedule.add("0 2 * * *", "append a line", "demo")
    s = schedule.Scheduler()
    assert s.tick(dt.datetime(2026, 12, 8, 3, 0)) == []
    assert s.tick(dt.datetime(2026, 12, 8, 2, 0)) == [item["id"]]
    for _ in range(100):
        if not s.running:
            break
        time.sleep(0.05)
    inbox = ledger.inbox()
    assert len(inbox) == 1 and inbox[0]["status"] == "ready"  # unattended work never self-merges
    assert schedule.remove(item["id"]) and schedule.load() == []


@pytest.fixture
def server(fo_home):
    srv = dashboard.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def _post(url, body, token):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", "x-fusionopen-token": token})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def test_dashboard_page_and_state(server):
    html = urllib.request.urlopen(server + "/").read().decode()
    assert dashboard.TOKEN in html and "FusionOpen" in html
    state = json.loads(urllib.request.urlopen(server + "/api/state").read())
    assert {"workers", "inbox", "runs", "schedules", "audit"} <= set(state)


def test_dashboard_actions_need_token(server):
    with pytest.raises(urllib.error.HTTPError) as e:
        _post(server + "/api/discard", {"run_id": "x"}, "wrong")
    assert e.value.code == 403
    with e.value as response:
        body = response.read()
        assert int(response.headers["Content-Length"]) == len(body)
        assert json.loads(body) == {"error": "bad token"}


def test_dashboard_rejects_before_body(server):
    # A client waiting for approval to send must get a complete response.
    conn = http.client.HTTPConnection(server.split("//")[1], timeout=3)
    try:
        conn.putrequest("POST", "/api/registry/save")
        conn.putheader("Content-Length", "8192")
        conn.putheader("Expect", "100-continue")
        conn.endheaders()
        with conn.getresponse() as response:
            assert response.status == 403
            assert json.loads(response.read()) == {"error": "bad token"}
    finally:
        conn.close()


def test_dashboard_runs_task_and_merges(server, fo_home, fake_agents, repo):
    write_config(fo_home, {"w": cli(fake_agents["edit"])})
    main(["project", "add", str(repo), "--name", "demo"])
    r = _post(server + "/api/task", {"task": "append a line", "project": "demo", "workers": "w"}, dashboard.TOKEN)
    assert r["started"]
    for _ in range(100):
        inbox = ledger.inbox()
        if inbox:
            break
        time.sleep(0.05)
    rid = inbox[0]["id"]
    diff = json.loads(urllib.request.urlopen(f"{server}/api/diff/{rid}").read())["diff"]
    assert "+edited" in diff
    _post(server + "/api/accept", {"run_id": rid}, dashboard.TOKEN)
    assert "edited" in (repo / "app.txt").read_text()
