"""Portable FusionOpen worker. This file must also run alone on standard Python."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import platform
import re
import secrets
import ssl
import sys
import time
from urllib.parse import urlsplit

TASKS = ("probe", "edge-text", "edge-frames")
VERSION = "FO15:"
LIMIT = 600 * 1024
ROUTES = {
    "edge-join": {"name", "project", "capabilities", "invite", "benchmark", "hardware"},
    "edge-sleep": {"seconds"}, "edge-benchmark": {"benchmark"},
    "enroll": {"name", "project", "capabilities"},
    "poll": set(), "launch": {"turn", "lease"}, "pulse": {"turn", "lease"},
    "finish": {"turn", "lease", "report"},
    "chunk": {"turn", "lease", "aid", "offset"},
    "upload": {"turn", "lease", "offset", "data", "digest", "name"},
}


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


def _memory():
    """OS-visible physical memory, never a promise of free memory."""
    if os.name == "nt":
        import ctypes
        # MEMORYSTATUSEX begins with two DWORDs followed by seven DWORDLONGs.
        values = (ctypes.c_uint64 * 8)()
        values[0] = ctypes.sizeof(values)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(values)):
            return values[1] // 2**20
    elif hasattr(os, "sysconf"):
        pages, size = os.sysconf("SC_PHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and size > 0:
            return pages * size // 2**20
    return None


def basic_hardware():
    system = platform.system().lower()
    arch = platform.machine().lower()
    system = "macos" if system == "darwin" else system
    arch = {"aarch64": "arm64", "amd64": "x86_64", "i386": "x86", "i686": "x86",
            "armv7l": "arm"}.get(arch, arch)
    memory = None
    try:
        memory = _memory()
    except (OSError, ValueError):
        pass
    return dict(system=system if system in ("linux", "macos", "windows") else "unknown",
                arch=arch if arch in ("x86_64", "arm64", "x86", "arm", "riscv64") else "unknown",
                threads=os.cpu_count(), ram_mib=memory, accelerators=None, tools=[], observed=int(time.time()))


def _vitals():
    try:
        import psutil
    except ImportError:
        raise ValueError("--share-vitals requires psutil (fusionopen[vitals])") from None
    sample = {"cpu": round(psutil.cpu_percent(interval=0.1))}
    try:
        battery = psutil.sensors_battery()
    except (AttributeError, NotImplementedError, OSError):
        battery = None
    if battery and 0 <= battery.percent <= 100:
        sample["battery"] = round(battery.percent)
        if battery.power_plugged is not None:
            sample["power"] = "plugged" if battery.power_plugged else "battery"
    return sample


def analyze(capability, text):
    """Fixed, bounded tasks. No interpreter, filesystem inputs, adapters or model access."""
    if not isinstance(text, str) or not 1 <= len(text) <= 2000:
        raise ValueError("provide 1–2000 characters")
    if capability == "edge-text":
        raw = text.encode("utf-8")
        result = dict(bytes=len(raw), lines=len(text.splitlines()), words=len(text.split()),
                      sha256=hashlib.sha256(raw).hexdigest())
    elif capability == "edge-frames":
        try:
            values = json.loads(text)
        except (ValueError, RecursionError):
            raise ValueError("expected a JSON array of frame times in milliseconds") from None
        if (not isinstance(values, list) or not 1 <= len(values) <= 256 or
                any(type(v) not in (int, float) or not 0 < v <= 60_000 for v in values)):
            raise ValueError("use 1–256 positive frame times in ms, each at most 60000")
        values.sort()
        n = len(values)
        result = {f"p{q}_ms": values[math.ceil(n * q / 100) - 1] for q in (50, 95, 99)}
        result.update(frames=n, over_60fps_budget=sum(v > 1000 / 60 for v in values))
    else:
        raise ValueError("unsupported edge operation")
    return json.dumps(result, sort_keys=True)


def benchmark():
    """Median microseconds per fixed workload. Bound loop count even on a slow host."""
    result = {}
    for tag, data in (("edge-text", "one two three\n" * 128), ("edge-frames", json.dumps([12.6, 18.1, 22.7, 9.0] * 64))):
        timings = []
        for _ in range(5):
            start = time.perf_counter_ns()
            for _ in range(20):
                analyze(tag, data)
            timings.append(max(1, (time.perf_counter_ns() - start) // 20_000))
        result[tag] = sorted(timings)[2]
    return result


def decode(code):
    """Parse only a local Relay invitation. The endpoint is never a browser link."""
    code = code.strip()
    if not code.startswith(VERSION) or len(code) > 2048:
        raise ValueError("expected a FusionOpen 0.15 invitation")
    try:
        data = json.loads(code[len(VERSION):])
        if not isinstance(data, dict) or set(data) != {"url", "pin", "invite", "project", "capabilities", "expires"}:
            raise ValueError
        addr = urlsplit(data["url"])
        host = ipaddress.IPv4Address(addr.hostname)
        tags = data["capabilities"]
        if (not (host.is_loopback or host in ipaddress.ip_network("100.64.0.0/10"))
                or not addr.port or data["url"] != f"https://{host}:{addr.port}"
                or not re.fullmatch("[a-f0-9]{64}", data["pin"]) or not re.fullmatch("[a-f0-9]{48}", data["invite"])
                or type(data["expires"]) is not int or data["expires"] <= time.time()
                or not isinstance(data["project"], str) or not data["project"].isprintable()
                or not 1 <= len(data["project"]) <= 120 or not isinstance(tags, list)
                or "probe" not in tags or sorted(set(tags)) != tags or any(tag not in TASKS for tag in tags)):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError, UnicodeError):
        raise ValueError("invalid or expired invitation") from None
    return data


def _path(profile):
    if not re.fullmatch("[A-Za-z0-9_-]{1,64}", profile):
        raise ValueError("use a simple profile name")
    folder = Path(os.environ.get("FUSIONOPEN_HOME", Path.home() / ".fusionopen")).expanduser() / "edge"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder / (profile + ".json")


def pair(code, name, profile, measure=True):
    issued = decode(code)
    path = _path(profile)
    if not name.strip() or not name.isprintable() or len(name) > 80:
        raise ValueError("choose a short, printable device name")
    peer = {k: issued[k] for k in ("url", "pin", "project", "capabilities")}
    peer["token"] = secrets.token_hex(32)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as stream:
        try:
            result = call(peer, "edge-join", name=name, project=peer["project"], capabilities=peer["capabilities"],
                          invite=issued["invite"], hardware=basic_hardware() if measure else None,
                          benchmark=benchmark() if measure else None)
            if (not isinstance(result, dict) or not re.fullmatch("device-[0-9a-f]{16}", str(result.get("id")))
                    or not re.fullmatch("[0-9A-F]{10}", str(result.get("code")))):
                raise ValueError("unexpected pairing response")
            json.dump(peer | {"id": result["id"]}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            path.unlink(missing_ok=True)
            raise
    return result


def _perform(peer, task, turn):
    tag = task["capability"]
    if task["project"] != peer["project"] or tag not in peer["capabilities"] or tag not in TASKS:
        raise ValueError("task outside the approved edge profile")
    if tag == "probe":
        evidence = hashlib.sha256("|".join((task["id"], turn, task["revision"] or "")).encode()).hexdigest()
    else:
        evidence = analyze(tag, task["need"])
    return {"outcome": "done", "evidence": evidence}


def wake(peer, path, *, share_vitals=False):
    """At most one small job per wake. Redeliver lost acknowledgements before polling."""
    def status():
        return {"vitals": _vitals()} if share_vitals else {}

    pending = path.with_suffix(".result")
    if not pending.exists():
        offer = call(peer, "poll", **status())
        if offer["state"] != "reserved":
            return offer["state"]
        ref = {k: offer[k] for k in ("turn", "lease")}
        launch = call(peer, "launch", **ref, **status())
        if launch["state"] != "running":
            return launch["state"]
        report = _perform(peer, offer["task"], ref["turn"])
        # A crash before the atomic rename leaves no partial receipt to replay.
        tmp = pending.with_suffix(".tmp-" + secrets.token_hex(6))
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            json.dump(ref | {"report": report}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, pending)
    saved = json.loads(pending.read_text(encoding="utf-8"))
    state = call(peer, "finish", **saved)["state"]
    if state in ("received", "expired"):
        pending.unlink(missing_ok=True)
    return state


def run(args):
    path = _path(args.profile)
    peer = json.loads(path.read_text(encoding="utf-8"))
    if args.every != 0 and not 30 <= args.every <= 86400:
        raise ValueError("choose a wake interval of 30–86400 seconds")
    while True:
        try:
            state = wake(peer, path, share_vitals=args.share_vitals)
            if state not in ("pending", "busy"):
                call(peer, "edge-sleep", seconds=args.every)
            print(state, flush=True)
        except PermissionError:
            raise
        except (OSError, http.client.HTTPException) as exc:
            if not args.every:
                raise RuntimeError("connection interrupted, wake again to resume") from exc
            print("connection interrupted", flush=True)
        if not args.every:
            return
        time.sleep(args.every)


def read_qr(filename):
    try:
        from PIL import Image
        import zxingcpp
    except ImportError:
        raise ValueError("reading a QR image requires Pillow and zxing-cpp, or paste the scanned text") from None
    with Image.open(filename) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError("crop the image to the invitation")
        tags = zxingcpp.read_barcodes(image.convert("L"), formats=zxingcpp.BarcodeFormat.QRCode)
    if len(tags) != 1:
        raise ValueError("expected exactly one QR code")
    return tags[0].text


def _pair(args):
    if args.qr:
        code = read_qr(args.qr)
    elif args.file:
        with Path(args.file).open(encoding="utf-8-sig") as f:
            code = f.read(2050)
    else:
        code = getpass.getpass("Paste private invitation from the QR or dashboard: ")
    issued = decode(code)
    print("Relay", issued["url"], "project", issued["project"], "offers", ", ".join(issued["capabilities"]))
    print("Sharing basic hardware and two timing samples." if not args.private else "Skipping hardware and timings.")
    if not args.yes and input("Pair with this coordinator? [y/N] ").strip().lower() != "y":
        return
    result = pair(code, args.name, args.profile, measure=not args.private)
    print("Device", result["id"], "enter code", result["code"], "in the owner dashboard within ten minutes.")
    print("After approval, run with the same profile to check for work.")


def _test(args):
    sample = benchmark()
    if args.publish:
        profile = json.loads(_path(args.profile).read_text(encoding="utf-8"))
        if call(profile, "edge-benchmark", benchmark=sample)["state"] != "received":
            raise ValueError("approve this device before publishing timings")
    print(json.dumps({"microseconds": sample}, indent=2))


def commands(parser):
    actions = parser.add_subparsers(dest="edge_action", required=True)
    pair_cmd = actions.add_parser("pair", help="join with an invitation and await owner approval")
    source = pair_cmd.add_mutually_exclusive_group()
    source.add_argument("--file", help="private invitation file, otherwise paste the scanned text")
    source.add_argument("--qr", help="scan a local QR image with Pillow and zxing-cpp")
    pair_cmd.add_argument("--name", required=True)
    pair_cmd.add_argument("--private", action="store_true", help="omit hardware and benchmark at pairing")
    pair_cmd.add_argument("--yes", action="store_true", help="pair without a confirmation prompt")
    pair_cmd.set_defaults(fn=_pair)
    run_cmd = actions.add_parser("run", help="wake for one job, then sleep")
    run_cmd.add_argument("--every", type=int, default=0, help="repeat every 30–86400 seconds")
    run_cmd.add_argument("--share-vitals", action="store_true", help="include CPU and available battery, requires psutil")
    run_cmd.set_defaults(fn=run)
    test = actions.add_parser("benchmark", help="time fixed workloads locally")
    test.add_argument("--publish", action="store_true", help="update timings on an approved pairing")
    test.set_defaults(fn=_test)
    for cmd in (pair_cmd, run_cmd, test):
        cmd.add_argument("--profile", default="default")
    return actions


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands(parser)
    args = parser.parse_args()
    try:
        args.fn(args)
    except (OSError, RuntimeError, ValueError, http.client.HTTPException) as exc:
        sys.exit(f"error: {exc}")
