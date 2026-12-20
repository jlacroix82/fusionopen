"""Worker-only HTTPS, including turn-scoped transfers. No dashboard or owner routes."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import json
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import ledger, team

LIMIT = 600 * 1024
ROUTES = {
    "enroll": {"name", "project", "capabilities"},
    "poll": set(), "launch": {"turn", "lease"}, "pulse": {"turn", "lease"},
    "finish": {"turn", "lease", "report"},
    "chunk": {"turn", "lease", "aid", "offset"},
    "upload": {"turn", "lease", "offset", "data", "digest", "name"},
}


def dispatch(op, token, body):
    keys = ROUTES.get(op)
    if op == "enroll" and isinstance(body, dict) and "spec" in body:
        keys = keys | {"spec"}
    if op in ("poll", "launch") and isinstance(body, dict) and "vitals" in body:
        keys = keys | {"vitals"}
    if keys is None or not isinstance(body, dict) or set(body) != keys:
        raise ValueError("invalid worker payload")
    if op == "enroll":
        return team.enroll(token=token, **body)
    return team.exchange(token, op, **body)


class WorkerHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _reply(self, code, data):
        blob = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(blob)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(blob)

    def do_POST(self):
        op = self.path.removeprefix("/v1/")
        if self.path != "/v1/" + op or op not in ROUTES:
            return self._reply(404, {})
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return self._reply(403, {})
        try:
            size = int(self.headers.get("content-length", "-1"))
            if not 0 < size <= (LIMIT if op == "upload" else 65536) or self.headers.get_content_type() != "application/json":
                raise ValueError
            body = json.loads(self.rfile.read(size).decode())
            result = dispatch(op, auth[7:], body)
        except PermissionError:
            return self._reply(403, {})
        except (ValueError, KeyError, TypeError, RecursionError):
            return self._reply(400, {})
        except OSError:
            return self._reply(503, {})
        self._reply(200, result)


class Relay(ThreadingHTTPServer):
    # Perform the handshake with a timeout on the request thread.
    def finish_request(self, request, client_address):
        request.settimeout(12)
        try:
            with self.context.wrap_socket(request, server_side=True) as tls:
                super().finish_request(tls, client_address)
        except (ssl.SSLError, TimeoutError, ConnectionError):
            pass


def serve(args):
    address = ipaddress.IPv4Address(args.bind)
    if not (address.is_loopback or address in ipaddress.ip_network("100.64.0.0/10")):
        raise ValueError("bind to a loopback or Tailscale IPv4 address")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(args.cert, args.key)
    der = ssl.PEM_cert_to_DER_cert(Path(args.cert).read_text(encoding="ascii"))
    with Relay((str(address), args.port), WorkerHandler) as server:
        server.context = ctx
        info = {"url": f"https://{address}:{server.server_port}", "pin": hashlib.sha256(der).hexdigest()}
        ledger.kv_set("worker_endpoint", json.dumps(info))
        print(json.dumps(info), flush=True)
        try:
            server.serve_forever()
        finally:
            ledger.kv_set("worker_endpoint", "")


def call(profile, op, **payload):
    """Bind authentication to the exact paired certificate before sending even the HTTP headers."""
    addr = urlsplit(profile["url"])
    if (addr.scheme != "https" or not addr.hostname or addr.username is not None
            or addr.path not in ("", "/") or addr.query or addr.fragment or op not in ROUTES):
        raise ValueError("expected an HTTPS worker endpoint")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # Trust anchor = SHA256 of the DER certificate from the owner's local dashboard.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(addr.hostname, addr.port, context=context, timeout=12)
    try:
        conn.connect()
        fingerprint = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(fingerprint, profile["pin"].lower()):
            raise PermissionError("server fingerprint changed; check with the owner")
        conn.auto_open = False
        conn.request("POST", "/v1/" + op, json.dumps(payload).encode(), {
            "Content-Type": "application/json", "Authorization": "Bearer " + profile["token"]})
        response = conn.getresponse()
        if response.status == 403:
            raise PermissionError("enrollment expired or device access denied")
        if response.status >= 500:
            raise ConnectionError("relay unavailable")
        if response.status != 200:
            raise ValueError("relay rejected the operation")
        return json.loads(response.read(LIMIT))
    finally:
        conn.close()
