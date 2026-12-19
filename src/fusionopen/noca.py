"""Small standalone client for NVIDIA NOCA's computer controller. No general request surface."""
from __future__ import annotations

import base64
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
from urllib.parse import urlsplit
import uuid

MAX_IMAGE = 16 * 1024**2
NETWORKS = tuple(map(ipaddress.ip_network, (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "100.64.0.0/10", "::1/128", "fc00::/7",
)))


def endpoint(address):
    """Trust an explicit private IP and a dedicated CA, never ambient proxies, DNS or redirects."""
    url = urlsplit(address)
    if (url.scheme != "https" or url.username is not None or url.path not in ("", "/")
            or url.query or url.fragment or not url.hostname or "%" in url.hostname or url.port == 0):
        raise ValueError("expected https://PRIVATE_IP:PORT with no credentials or path")
    ip = ipaddress.ip_address(url.hostname)
    if not any(ip in network for network in NETWORKS):
        raise ValueError("controller must have a local, private or tailnet address")
    host = f"[{ip}]" if ip.version == 6 else str(ip)
    return f"https://{host}:{url.port or 8000}"


def credentials(ca, token_file):
    ca, token = Path(ca), Path(token_file)
    if any(p.is_symlink() or not p.is_file() for p in (ca, token)):
        raise ValueError("use regular credential files")
    if os.name != "nt" and token.stat().st_mode & 0o077:
        raise ValueError("restrict token file permissions to its owner")
    with token.open("rb") as f:
        raw = f.read(4097).strip()
    if not re.fullmatch(rb"[!-~]{16,4096}", raw):
        raise ValueError("expected one private client bearer token")
    return ssl.create_default_context(cafile=str(ca)), raw.decode("ascii")


def button_pin(raw, x, y):
    from .visual import _image
    im = _image(raw)
    if (type(x) is not int or type(y) is not int or not 32 <= x <= im.width - 32
            or not 16 <= y <= im.height - 16):
        raise ValueError("select a replay button with a full 64 × 32 pixel reference area")
    patch = im.crop((x - 32, y - 16, x + 32, y + 16))
    if max(hi - lo for lo, hi in patch.getextrema()) < 16:
        raise ValueError("select a distinctive part of the replay button")
    return dict(x=x, y=y, width=im.width, height=im.height, digest=hashlib.sha256(patch.tobytes()).hexdigest())


class Computer:
    def __init__(self, profile):
        self.url = urlsplit(endpoint(profile["endpoint"]))
        self.context, self.token = credentials(profile["ca"], profile["token_file"])
        self.button = json.loads(profile["button"]) if profile["button"] else None

    def _request(self, path, body=None, *, binary=False):
        conn = http.client.HTTPSConnection(self.url.hostname, self.url.port, context=self.context, timeout=12)
        try:
            headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}
            conn.request("GET" if body is None else "POST", path,
                         body=None if body is None else json.dumps(body), headers=headers)
            res = conn.getresponse()
            if res.status != 200:
                raise ValueError(f"NOCA returned HTTP {res.status}. Check display, scope and controller readiness.")
            raw = res.read(MAX_IMAGE + 1)
            if len(raw) > MAX_IMAGE:
                raise ValueError("oversized NOCA response")
            if binary:
                return raw
            result = json.loads(raw)
            if not isinstance(result, dict) or result.get("ok") is not True or not isinstance(result.get("data"), dict):
                raise ValueError("NOCA did not confirm the operation")
            return result["data"]
        except (OSError, http.client.HTTPException, json.JSONDecodeError, UnicodeError, RecursionError):
            raise ValueError("NOCA transport or response failed. Check the target before retrying.") from None
        finally:
            conn.close()

    def screenshot(self):
        state = self._request("/screenshot/").get("state")
        if not isinstance(state, dict) or not isinstance(state.get("image"), dict):
            raise ValueError("missing NOCA observation")
        image = state["image"]
        if image.get("media_type") != "image/png":
            raise ValueError("expected a PNG observation")
        if image.get("disposition") == "inline" and isinstance(image.get("base64"), str):
            raw = base64.b64decode(image["base64"], validate=True)
        elif image.get("disposition") == "artifact" and re.fullmatch(
                r"artifact_[A-Za-z0-9_-]{4,119}", str(image.get("artifact_id"))):
            raw = self._request("/artifacts/" + image["artifact_id"], binary=True)
        else:
            raise ValueError("invalid NOCA image reference")
        if (not raw.startswith(b"\x89PNG\r\n\x1a\n") or image.get("decoded_bytes") != len(raw)
                or image.get("sha256") != hashlib.sha256(raw).hexdigest()):
            raise ValueError("NOCA screenshot failed integrity check")
        header = state.get("header")
        return raw, header.get("state_id") if isinstance(header, dict) else None

    def trigger(self):
        """One pinned button against a fresh observation. Never replay on failure."""
        if not self.button:
            raise ValueError("desktop is observation only")
        raw, state = self.screenshot()
        if not isinstance(state, str) or not re.fullmatch(r"state_[A-Za-z0-9_-]{4,122}", state):
            raise ValueError("missing NOCA visual state")
        x, y = self.button["x"], self.button["y"]
        if button_pin(raw, x, y) != self.button:
            raise ValueError("replay button or screen geometry changed")
        point = {"space": "capture_px", "x": x, "y": y}
        result = self._request("/mouse/click", dict(state_id=state, target={"point": point},
                                                     idempotency_key=uuid.uuid4().hex))
        rows = result.get("results")
        if (result.get("base_state_id") != state or not isinstance(rows, list) or len(rows) != 1
                or not isinstance(rows[0], dict) or rows[0].get("action") != "click"
                or rows[0].get("dispatched") is not True or rows[0].get("error")
                or not isinstance(rows[0].get("execution"), dict)
                or rows[0]["execution"].get("status") != "dispatched"):
            raise ValueError("NOCA did not confirm dispatch. Check the target before retrying.")
