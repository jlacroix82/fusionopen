"""Drives the `fo serve` inbox in headless Chromium.

Skipped unless Playwright and its Chromium are installed
(`pip install -e ".[browser]" && python -m playwright install chromium`).
Set FO_CHROMIUM to use an existing Chromium binary instead of Playwright's download.
"""
import os
import subprocess
import threading

import pytest

from fusionopen import config, dashboard, engine, ledger, orchestrator
from fusionopen.cli import main

from .conftest import write_config

if os.environ.get("FO_REQUIRE_BROWSER"):  # CI sets this so a broken setup can't pass silently
    import playwright.sync_api as sync_api
else:
    sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def page(fo_home):
    srv = dashboard.make_server(0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    errors = []
    try:
        with sync_api.sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(executable_path=os.environ.get("FO_CHROMIUM") or None)
            except sync_api.Error as e:
                if os.environ.get("FO_REQUIRE_BROWSER"):
                    raise
                pytest.skip(f"no Chromium for Playwright ({str(e).splitlines()[0]})")
            pg = browser.new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("dialog", lambda d: d.accept())
            pg.base = f"http://127.0.0.1:{srv.server_port}/"
            yield pg
            browser.close()
    finally:
        srv.shutdown()
        thread.join(10)
        srv.server_close()
    assert errors == []


def test_merge_conflict_and_discard_from_the_inbox(page, fo_home, fake_agents, repo, tmp_path):
    expect = sync_api.expect
    other = tmp_path / "bin" / "other.py"
    other.write_text("open('app.txt','a').write('something else\\n'); print('wrote')")
    commands = {"w": fake_agents["edit"], "other": [fake_agents["edit"][0], str(other)]}
    write_config(fo_home, {n: {"type": "cli", "command": c + ["{prompt}"], "tier": "strong", "enabled": True}
                           for n, c in commands.items()})
    main(["project", "add", str(repo), "--name", "demo"])
    cfg = config.load()

    def run(task, worker):
        project = cfg.projects["demo"]
        return engine.execute(cfg, orchestrator.make_plan(cfg, task, project, workers=[worker]), project, task).run_id

    first = run("append a line <img src=x onerror=window.pwned=1>", "w")
    clash = run("append something else", "other")

    page.goto(page.base)
    page.click('header [data-page="queue"]')
    expect(page.locator("#inbox")).to_contain_text("<img src=x")
    assert page.evaluate("window.pwned") is None

    page.click('header [data-page="traces"]')
    page.select_option("#tr-project", "demo")
    expect(page.locator("#tr-runs button")).to_have_count(2)
    expect(page.locator("#tr-cards")).to_contain_text("No labels")
    page.check("#tr-check")
    page.click("#tr-filter button")
    expect(page.locator("#tr-result")).to_contain_text("no passing check")
    page.locator("#tr-position").press("Home")
    expect(page.locator("#tr-result tbody tr")).to_have_count(1)
    expect(page.locator("#tr-export")).to_be_disabled()
    page.click('header [data-page="queue"]')

    def decide(rid, kind):
        if page.locator("#details").is_visible():
            page.locator("#details").evaluate("d => d.close()")
        page.locator(f'#inbox [data-action="run"][data-id="{rid}"]').first.click()
        page.locator(f'#details [data-action="{kind}"][data-id="{rid}"]').click()

    decide(first, "merge")
    expect(page.locator("#notice")).to_contain_text("Decision recorded")
    assert ledger.get_run(first)["status"] == "merged"

    decide(clash, "merge")
    expect(page.locator("#notice.bad")).to_contain_text("left as it was")
    assert ledger.get_run(clash)["status"] == "ready"
    assert (repo / "app.txt").read_text() == "hello\nedited\n"
    assert subprocess.run(["git", "-C", str(repo), "status", "--porcelain"],
                          capture_output=True, text=True).stdout == ""

    decide(clash, "discard")
    expect(page.locator(f'#inbox [data-id="{clash}"]')).to_have_count(0)
    assert ledger.get_run(clash)["status"] == "discarded"


def test_owner_settings_hide_optional_integrations(page):
    expect = sync_api.expect
    page.goto(page.base)
    page.locator('[data-page="settings"]').click()
    switches = page.get_by_role("switch")
    expect(switches).to_have_count(6)
    home = page.get_by_role("switch", name="Home device inventory")
    expect(home).to_have_attribute("aria-checked", "false")
    home.click()
    expect(home).to_have_attribute("aria-checked", "true")
    page.locator('[data-page="network"]').click()
    expect(page.locator("#register-desktop")).not_to_be_visible()
    expect(page.locator('#device-kind option[value="sensor"]')).to_have_count(1)
    page.locator('[data-page="settings"]').click()
    home.click()
    expect(home).to_have_attribute("aria-checked", "false")
    page.reload()
    page.locator('[data-page="network"]').click()
    expect(page.locator('#device-kind option[value="phone"]')).to_have_count(1)
    expect(page.locator('#device-kind option[value="sensor"]')).to_have_count(0)
