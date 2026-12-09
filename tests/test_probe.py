import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from fusionopen import config, probe
from fusionopen.cli import main

from .conftest import write_config


def make_server(tools: bool, anthropic: bool = False, models: bool = True):
    class H(BaseHTTPRequestHandler):
        def _json(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.endswith("/models") and models:
                return self._json(200, {"data": [{"id": "m1"}, {"id": "m2"}]})
            self._json(404, {"error": "no"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            if anthropic and self.path.endswith("/messages"):
                blocks = [{"type": "tool_use", "name": "get_time", "input": {"city": "Paris"}}] \
                    if tools and body.get("tools") else [{"type": "text", "text": "OK"}]
                return self._json(200, {"content": blocks})
            if not anthropic and self.path.endswith("/chat/completions"):
                msg = {"role": "assistant", "content": "OK"}
                if tools and body.get("tools"):
                    msg = {"role": "assistant", "content": None,
                           "tool_calls": [{"type": "function", "function": {"name": "get_time", "arguments": "{}"}}]}
                return self._json(200, {"choices": [{"message": msg}]})
            self._json(404, {"error": "no"})

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.mark.parametrize("url,local", [
    ("http://localhost:11434/v1", True), ("http://127.0.0.1:8000/v1", True),
    ("http://192.168.1.20:1234/v1", True), ("http://gpu-box.local:8080/v1", True),
    ("https://openrouter.ai/api/v1", False), ("http://172.40.0.1/v1", False),
])
def test_is_local(url, local):
    assert probe.is_local(url) is local


@pytest.mark.parametrize("tools", [True, False])
def test_openai_compatible_probe(fo_home, tools):
    srv = make_server(tools)
    try:
        write_config(fo_home, {}, extra={"providers": {"local": {"base_url": f"http://127.0.0.1:{srv.server_port}/v1"}}})
        r = probe.probe(config.load(), "local")
        assert r.reachable and r.models == ["m1", "m2"] and r.model == "m1"
        assert r.chat is True and r.tools is tools
    finally:
        srv.shutdown()


def test_anthropic_compatible_probe_uses_worker_model(fo_home):
    srv = make_server(True, anthropic=True, models=False)
    try:
        write_config(fo_home, {"w": {"type": "api", "provider": "loc", "model": "my-model", "enabled": True}},
                     extra={"providers": {"loc": {"kind": "anthropic",
                                                  "base_url": f"http://127.0.0.1:{srv.server_port}/v1"}}})
        r = probe.probe(config.load(), "loc")
        assert r.reachable and r.model == "my-model" and r.chat and r.tools
        assert any("/models" in n for n in r.notes)
    finally:
        srv.shutdown()


def test_unreachable_endpoint(fo_home):
    write_config(fo_home, {}, extra={"providers": {"local": {"base_url": "http://127.0.0.1:9/v1"}}})
    r = probe.probe(config.load(), "local")
    assert not r.reachable and "UNREACHABLE" in r.line()


def test_doctor_probes_local_but_not_remote(fo_home, capsys):
    srv = make_server(True)
    try:
        write_config(fo_home, {}, extra={"providers": {
            "local": {"base_url": f"http://127.0.0.1:{srv.server_port}/v1"},
            "openrouter": {"base_url": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY"}}})
        main(["doctor"])
        out = capsys.readouterr().out
        assert "chat=yes" in out and "tools=yes" in out and "openrouter" not in out.split("endpoints")[1]
    finally:
        srv.shutdown()
