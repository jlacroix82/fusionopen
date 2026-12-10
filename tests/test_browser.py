"""Drives the `fo serve` dashboard in headless Chromium.

Skipped unless Playwright and its Chromium are installed
(`pip install -e ".[browser]" && python -m playwright install chromium`).
Set FO_CHROMIUM to use an existing Chromium binary instead of Playwright's download.
"""

import os
import subprocess
import threading

import pytest

from fusionopen import config, dashboard, engine, ledger, orchestrator, schedule
from fusionopen.cli import main

from .conftest import write_config

sync_api = pytest.importorskip("playwright.sync_api")


def cli(cmd, **kw):
    d = {"type": "cli", "command": cmd + ["{prompt}"], "readonly_command": cmd + ["{prompt}"],
         "tier": "strong", "enabled": True}
    d.update(kw)
    return d


def _run(task, workers, project="demo"):
    cfg = config.load()
    proj = cfg.projects.get(project)
    return engine.execute(cfg, orchestrator.make_plan(cfg, task, proj, workers=workers), proj, task)


@pytest.fixture
def page(fo_home):
    srv = dashboard.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    errors = []
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(executable_path=os.environ.get("FO_CHROMIUM") or None)
        except sync_api.Error as e:
            if os.environ.get("FO_REQUIRE_BROWSER"):  # CI sets this so a broken setup can't pass silently
                raise
            pytest.skip(f"no Chromium for Playwright ({str(e).splitlines()[0]}); run `playwright install chromium`")
        pg = browser.new_page()
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 400" not in m.text
              else None)
        pg.on("dialog", lambda d: d.accept())
        pg.base = f"http://127.0.0.1:{srv.server_port}/"
        pg.errors = errors
        yield pg
        browser.close()
    srv.shutdown()
    assert errors == [], errors


def _flash(pg, text):
    sync_api.expect(pg.locator("#msg")).to_contain_text(text)


def test_dashboard_in_browser(page, fo_home, fake_agents, repo, tmp_path):
    expect = sync_api.expect
    other = tmp_path / "bin" / "other.py"
    other.write_text("open('app.txt','a').write('something else\\n'); print('wrote')")
    write_config(fo_home, {"w": cli(fake_agents["edit"]), "sec": cli(fake_agents["secret"]),
                           "ans": cli(fake_agents["answer"]), "lim": cli(fake_agents["limit"]),
                           "ghost": cli(["fo-not-installed-xyz"]), "oth": cli([fake_agents["edit"][0], str(other)]), "off": cli(fake_agents["edit"], enabled=False)})
    main(["project", "add", str(repo), "--name", "demo"])
    ready = _run("append a line <script>window.pwned=1</script>", ["w"])
    blocked = _run("write a secret", ["sec"])
    answered = _run("what is it?", ["ans"], project=None)
    failed = _run("hit a limit", ["lim"])
    clash = _run("append something else", ["oth"])
    assert [o.status for o in (ready, blocked, answered, failed, clash)] == [
        "ready", "blocked", "answered", "failed", "ready"]
    schedule.add("0 2 * * *", "nightly deps", "demo")

    pg = page
    pg.goto(pg.base)
    expect(pg.locator("#orch")).to_have_text("orchestrator: rules")

    # Every view renders the seeded state, and task text is shown as text, not HTML.
    expect(pg.locator("#inbox tr")).to_have_count(4)
    expect(pg.locator(f"#inbox tr:has-text('{blocked.run_id}') .pill")).to_have_text("blocked")
    expect(pg.locator("#inbox")).to_contain_text("<script>window.pwned=1</script>")
    assert pg.evaluate("window.pwned") is None
    states = {n: pg.locator(f"#workers tr:has(td:text-is('{n}')) td").nth(3).inner_text()
              for n in ("w", "ghost", "lim", "off")}
    assert states == {"w": "ready", "ghost": "not installed", "lim": "cooling down", "off": "off"}
    expect(pg.locator("#workers tr:has(td:text-is('w')) td").nth(2)).not_to_be_empty()
    expect(pg.locator("#runs tr")).to_have_count(6)
    expect(pg.locator("#schedules")).to_contain_text("nightly deps")
    expect(pg.locator("#audit")).to_contain_text("run_failed")
    assert pg.locator("#task select[name=project] option").all_inner_texts() == ["no project (ask only)", "demo"]
    assert pg.locator("#sched select[name=project] option").all_inner_texts() == ["demo"]

    # Run detail: a code run shows its diff, an answer shows its summary, a failure says why.
    pg.click(f"#inbox tr:has-text('{ready.run_id}') button:has-text('Diff')")
    expect(pg.locator("#detail")).to_be_visible()
    expect(pg.locator("#detail-id")).to_have_text(ready.run_id)
    expect(pg.locator("#detail-body .add")).to_contain_text("+edited")
    pg.click(f"#runs a:has-text('{answered.run_id}')")
    expect(pg.locator("#detail-body")).to_contain_text("answer:")
    pg.click(f"#runs a:has-text('{failed.run_id}')")
    expect(pg.locator("#detail-body")).to_contain_text("usage limit reached")

    # Schedules: add, reject bad cron, remove.
    pg.fill("#sched input[name=cron]", "*/15 * * * *")
    pg.fill("#sched input[name=task]", "tidy up")
    pg.click("#sched button")
    _flash(pg, "Schedule added")
    expect(pg.locator("#schedules tr")).to_have_count(3)
    pg.fill("#sched input[name=cron]", "bad")
    pg.fill("#sched input[name=task]", "x")
    pg.click("#sched button")
    _flash(pg, "cron needs 5 fields")
    pg.click("#schedules tr:has-text('nightly deps') button")
    expect(pg.locator("#schedules tr")).to_have_count(2)
    assert [i["task"] for i in schedule.load()] == ["tidy up"]

    # New task form: a code run lands in the inbox; an unknown worker is reported.
    pg.fill("#task input[name=task]", "x")
    pg.fill("#task input[name=workers]", "nope")
    pg.click("#task button")
    _flash(pg, "not defined")
    pg.fill("#task input[name=task]", "append from the browser")
    pg.select_option("#task select[name=project]", "demo")
    pg.fill("#task input[name=workers]", "w")
    pg.click("#task button")
    _flash(pg, "Started: single via w")
    expect(pg.locator("#inbox tr:has-text('append from the browser')")).to_have_count(1, timeout=10000)
    fresh = next(r["id"] for r in ledger.inbox() if r["task"] == "append from the browser")

    # Run controls: merge a ready run, merge a blocked one (confirm dialog), discard one.
    pg.click(f"#inbox tr:has-text('{ready.run_id}') button:has-text('Diff')")
    expect(pg.locator("#detail-id")).to_have_text(ready.run_id)
    pg.click(f"#inbox tr:has-text('{ready.run_id}') button:has-text('Merge')")
    _flash(pg, "Merged " + ready.run_id)
    expect(pg.locator("#detail-body .pill").first).to_have_text("merged")  # open detail refreshes
    pg.click(f"#inbox tr:has-text('{blocked.run_id}') button:has-text('Merge')")
    _flash(pg, "Merged " + blocked.run_id)
    # This run appended a different line to the same file: a real conflict. The merge must be
    # backed out, leaving the user's checkout clean and the run still in the inbox.
    pg.click(f"#inbox tr:has-text('{clash.run_id}') button:has-text('Merge')")
    _flash(pg, "could not merge")
    assert ledger.get_run(clash.run_id)["status"] == "ready"
    assert "<<<<<<<" not in (repo / "app.txt").read_text()
    assert subprocess.run(["git", "-C", str(repo), "status", "--porcelain"],
                          capture_output=True, text=True).stdout == ""
    pg.click(f"#inbox tr:has-text('{fresh}') button:has-text('Discard')")
    _flash(pg, "Discarded " + fresh)
    expect(pg.locator("#inbox tr")).to_have_count(2)  # header + the conflicting run
    assert ledger.get_run(fresh)["status"] == "discarded"
    expect(pg.locator("#audit")).to_contain_text("discarded")
