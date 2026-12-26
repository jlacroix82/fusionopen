"""Exercise the HTTP service over real loopback, with the official MCP client and a browser cookie jar."""
import asyncio
import importlib.metadata
import json
import socket
import threading
import time

import pytest

pytest.importorskip("mcp")
if tuple(map(int, importlib.metadata.version("mcp").split(".")[:2])) < (2, 3):
    pytest.skip("requires the companion extra", allow_module_level=True)
import httpx2
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

from fusionopen import artifacts, companion as c, companion_http as service, config, ledger


@pytest.fixture
def running(fo_home, tmp_path):
    from fusionopen import features
    features.change("media_sharing", True)
    config.save_projects({p: config.Project(p, tmp_path / p, isolation="none") for p in ("Demo", "Other")})
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    app = service.application(origin)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none", proxy_headers=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        until = time.monotonic() + 8
        while not server.started and time.monotonic() < until and thread.is_alive():
            time.sleep(.02)
        assert server.started
        yield origin
    finally:
        server.should_exit = True
        thread.join(8)
        sock.close()
        assert not thread.is_alive()


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.30", "100.100.5.1", "localhost", "::", "8.8.8.8"])
def test_plaintext_is_loopback_only(host):
    with pytest.raises(ValueError):
        service.address(host, 8776, None, None, None)


def test_origin_rules():
    assert service.address("127.0.0.1", 8776, None, None, None) == "http://127.0.0.1:8776"
    assert service.address("100.99.1.1", 443, "https://test.ts.net", "cert", "key") == "https://test.ts.net"
    for origin in ("https://test:8776/extra", "http://test:8776", "https://test:8080", "https://a@test:8776"):
        with pytest.raises(ValueError):
            service.address("100.99.1.1", 8776, origin, "cert", "key")


def test_sdk_interoperability_and_isolation(running):
    async def check(project, scopes):
        grant = c.issue(project, "Cherry", "mcp", scopes)
        headers = {"Authorization": "Bearer " + grant["key"]}
        async with httpx2.AsyncClient(headers=headers, trust_env=False, timeout=8) as http:
            async with streamable_http_client(running + "/mcp", http_client=http) as streams:
                async with ClientSession(*streams[:2]) as client:
                    await client.initialize()
                    names = {t.name for t in (await client.list_tools()).tools}
                    expected = {"project_status"}
                    if "usage" in scopes:
                        expected.add("model_usage")
                    if "media" in scopes:
                        expected.add("published_captures")
                    assert names == expected
                    for tool in names:
                        result = await client.call_tool(tool, {})
                        assert not result.is_error, result.content
                        assert json.loads(result.content[0].text)["project"] == project
                    denied = await client.call_tool("submit_task", {"task": "ignored"})
                    assert denied.is_error
        c.revoke(project, grant["id"])
        async with httpx2.AsyncClient(headers=headers, trust_env=False) as http:
            assert (await http.post(running + "/mcp", json={})).status_code == 401

    async def run():
        await asyncio.gather(check("Demo", ["usage", "media"]), check("Other", ["usage", "media"]), check("Other", []))

    asyncio.run(run())
    with ledger.db() as db:
        assert db.execute("select count(*) from jobs").fetchone()[0] == 0


def test_http_scopes_and_playback(running, tmp_path):
    browser = c.issue("Demo", "tablet", "browser", ["media", "usage"])
    mcp = c.issue("Demo", "Cherry", "mcp", ["media"])
    img = tmp_path / "demo.png"
    Image.new("RGB", (32, 32)).save(img)
    aid = artifacts.add("Demo", img, "evidence")
    cid = c.publish("Demo", aid, "First light")["id"]
    headers = {"origin": running, "x-fusionopen": "companion"}
    bearer = {"Authorization": "Bearer " + browser["key"]}
    with httpx2.Client(base_url=running, trust_env=False) as http:
        assert http.get("/report/24").status_code == 401
        assert http.post("/mcp", headers=bearer).status_code == 401
        assert http.post("/login", headers=bearer).status_code == 403
        assert http.get("/report/24", headers={"host": "other.test"}).status_code == 403
        assert http.get("/report/24?token=x").status_code == 403
        assert http.post("/login", headers=headers | {"Authorization": "Bearer " + mcp["key"]}).status_code == 401
        login = http.post("/login", headers=headers | bearer)
        assert login.status_code == 204
        cookie = login.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and browser["key"] not in cookie
        assert "no-store" in login.headers["cache-control"]
        assert http.get("/mcp").status_code == 401
        assert http.get("/api/state").status_code == 404
        assert http.get("/report/24", headers={"origin": "https://other.test"}).status_code == 403
        assert http.get("/report/24").json()["media"][0]["id"] == cid
        assert http.get("/report/0").status_code == 400
        assert http.post("/decision", json={}, headers=headers).status_code == 400
        assert http.post("/decision", json={"request": "a", "version": "v", "action": "accept"},
                         headers=headers).status_code == 401
        link = "/media/" + cid
        assert http.get(link, headers={"range": "bytes=0-7"}).content == img.read_bytes()[:8]
        assert http.get(link, headers={"range": "bytes=0-1,3-4"}).status_code == 416
        assert http.get(link).headers["content-type"] == "image/png"
        c.withdraw("Demo", cid)
        assert http.get(link).status_code == 404
        c.revoke("Demo", browser["id"])
        assert http.get("/report/24").status_code == 401

def test_mobile_http_requires_live_browser_and_origin(running):
    grant = c.issue("Demo", "test", "browser", ["directions"])
    headers = {"Origin": running, "X-FusionOpen": "companion"}
    data = {"op": "note", "nonce": "once", "message": "Test", "anchor": None}
    with httpx2.Client(base_url=running, trust_env=False) as client:
        assert client.post("/studio", headers=headers, json=data).status_code == 401
        assert client.post("/login", headers=headers | {"Authorization": "Bearer " + grant["key"]}).status_code == 204
        assert client.post("/studio", json=data).status_code == 403
        assert client.post("/studio", headers=headers, json=data).status_code == 200
        assert client.post("/studio", headers=headers, json=data | {"op": "merge"}).status_code == 409
        c.revoke("Demo", grant["id"])
        assert client.post("/studio", headers=headers, json=data).status_code == 401
