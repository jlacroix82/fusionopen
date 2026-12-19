"""Local hardware observations. Neither tool presence nor a benchmark grants an adapter."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import time

from . import ledger

SYSTEMS = ("linux", "windows", "macos")
ARCHES = ("x86_64", "arm64", "x86", "arm", "riscv64")
TOOLS = ("git", "godot", "ffmpeg", "ffprobe", "blender", "hermes", "codex", "claude",
         "docker", "cmake", "ninja", "nvcc", "vulkaninfo", "bwrap", "xvfb", "ollama")
MAX_AGE = 30 * 86400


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


def _accelerators(lines):
    rows = []
    for name, driver, memory in csv.reader(lines, skipinitialspace=True):
        rows.append(dict(kind="npu" if re.search(r"\bNPU\b", name, re.I) else "gpu",
                         name=name.strip(), driver=driver.strip(),
                         reported_mib=(int(memory) or None) if memory.isdecimal() else None))
    return rows or None


def _nvidia():
    # Never resolve an executable in the caller's checkout or run the tools being inventoried.
    if os.name == "nt":
        import ctypes
        folder = ctypes.create_unicode_buffer(32768)
        if not 0 < ctypes.windll.kernel32.GetSystemDirectoryW(folder, len(folder)) < len(folder):
            return None
        path = Path(folder.value) / "nvidia-smi.exe"
    else:
        path = Path("/usr/bin/nvidia-smi")
    if not path.is_file():
        return None
    raw = subprocess.check_output([str(path), "--query-gpu=name,driver_version,memory.total",
                                   "--format=csv,noheader,nounits"], text=True, timeout=4,
                                  stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return _accelerators(raw.splitlines())


def inspect_host(*, accelerators=True):
    """Opt-in, local and bounded. Excludes hostnames, paths, network and device identifiers."""
    system = platform.system().lower()
    arch = platform.machine().lower()
    system = "macos" if system == "darwin" else system
    arch = {"aarch64": "arm64", "amd64": "x86_64", "i386": "x86", "i686": "x86",
            "armv7l": "arm"}.get(arch, arch)
    memory = devices = None
    try:
        memory = _memory()
    except (OSError, ValueError):
        pass
    if accelerators:
        try:
            devices = _nvidia()
        except (OSError, ValueError, csv.Error, subprocess.SubprocessError):
            pass
    tools = [t for t in TOOLS if shutil.which("Xvfb" if t == "xvfb" else t)]
    return validate(dict(system=system if system in SYSTEMS else "unknown",
                         arch=arch if arch in ARCHES else "unknown", threads=os.cpu_count(),
                         ram_mib=memory, accelerators=devices, tools=tools, observed=int(time.time())))


def _integer(n, limit, nullable=False):
    return (nullable and n is None) or (type(n) is int and 0 < n <= limit)


def validate(data):
    """Strict wire schema. Never retain arbitrary extra fields supplied by a peer."""
    if (type(data) is not dict or set(data) != {"system", "arch", "threads", "ram_mib",
                                               "accelerators", "tools", "observed"}
            or data["system"] not in (*SYSTEMS, "unknown") or data["arch"] not in (*ARCHES, "unknown")
            or not _integer(data["threads"], 65536, True) or not _integer(data["ram_mib"], 2**34, True)
            or not _integer(data["observed"], 2**40) or data["observed"] > time.time() + 60
            or type(data["tools"]) is not list or not all(t in TOOLS for t in data["tools"])
            or len(set(data["tools"])) != len(data["tools"])):
        raise ValueError("invalid hardware snapshot")
    chips = data["accelerators"]
    if chips is not None:
        if type(chips) is not list or len(chips) > 128:
            raise ValueError("invalid accelerator list")
        for chip in chips:
            if (type(chip) is not dict or set(chip) != {"kind", "name", "driver", "reported_mib"}
                    or chip["kind"] not in ("gpu", "npu")
                    or not _integer(chip["reported_mib"], 2**34, True)
                    or not all(isinstance(chip[k], str) and re.fullmatch(r"[ -~]{1,140}", chip[k])
                               for k in ("name", "driver"))):
                raise ValueError("invalid accelerator")
    return data


def constraints(*, system="", arch="", tool="", threads=0):
    if (system not in ("", *SYSTEMS) or arch not in ("", *ARCHES) or tool not in ("", *TOOLS)
            or type(threads) is not int or not 0 <= threads <= 65536):
        raise ValueError("invalid OS, architecture, tool or CPU thread requirement")
    # Omit empty constraints to keep existing request fingerprints stable.
    return {k: v for k, v in dict(system=system, arch=arch, tool=tool, threads=threads).items() if v}


def fresh(profile):
    return bool(profile and -60 <= time.time() - profile["observed"] < MAX_AGE)


def mismatch(spec, need):
    """Pairing limits cap physical totals. Only affirmative evidence can satisfy a minimum."""
    profile = spec.get("hardware")
    extra = any(need.get(k) for k in ("system", "arch", "threads", "tool"))
    if not (extra or need.get("gpus") or need.get("ram_gb")):
        return ""
    if profile and not fresh(profile):
        return "hardware snapshot expired"
    if not profile and extra:
        return "hardware unknown"
    if profile:
        if need.get("system") and profile["system"] != need["system"]:
            return "OS mismatch or unknown"
        if need.get("arch") and profile["arch"] != need["arch"]:
            return "architecture mismatch or unknown"
        if need.get("tool") and need["tool"] not in profile["tools"]:
            return "tool missing from PATH snapshot"
        if need.get("threads", 0) > (profile["threads"] or 0):
            return "insufficient or unknown CPU threads"
    for key, label in (("gpus", "GPUs"), ("ram_gb", "RAM")):
        if not need.get(key):
            continue
        limit = spec.get(key, 0)
        measured = None
        if profile and key == "gpus" and profile["accelerators"] is not None:
            measured = sum(c["kind"] == "gpu" for c in profile["accelerators"])
        if profile and key == "ram_gb" and profile["ram_mib"] is not None:
            measured = profile["ram_mib"] // 1024
        if ((limit and limit < need[key]) or (measured is not None and measured < need[key])
                or (not limit and measured is None)):
            return "insufficient or unknown " + label
    return ""


def local_issue(worker):
    if not worker.requires:
        return ""
    profile = inspect_host(accelerators=bool(worker.requires.get("gpus")))
    return mismatch({"hardware": profile}, worker.requires)


def bind(device, report, station=None):
    """Only the coordinator owner links a reviewed snapshot to an approved identity."""
    with Path(report).open("rb") as f:
        raw = f.read(65537)
    if len(raw) > 65536:
        raise ValueError("snapshot too large")
    data = validate(json.loads(raw))
    if not fresh(data):
        raise ValueError("collect a fresh hardware snapshot")
    with ledger.db(write=True) as con:
        d = con.execute("select project from devices where id=? and state='approved'", (device,)).fetchone()
        if not d:
            raise ValueError("choose an approved device ID")
        if station is not None:
            # A physical workstation can serve a board outside the peer's project.
            # Only this owner action associates a snapshot. Neither grant changes.
            s = con.execute("select name from gpu_stations where name=?", (station,)).fetchone()
            if not s or con.execute("select 1 from hardware_profiles where station=? and device<>?",
                                    (station, device)).fetchone():
                raise ValueError("choose an unlinked GPU workstation")
            station = s["name"]
        con.execute("""insert into hardware_profiles values(?,?,?) on conflict(device)
                       do update set station=excluded.station, data=excluded.data""",
                    (device, station, json.dumps(data)))
    return dict(device=device, station=station, hardware=data)


def forget(device):
    with ledger.db(write=True) as con:
        return dict(removed=bool(con.execute("delete from hardware_profiles where device=?", (device,)).rowcount))


def flags(cmd):
    cmd.add_argument("--system", choices=SYSTEMS, default="")
    cmd.add_argument("--arch", choices=ARCHES, default="")
    cmd.add_argument("--tool", choices=TOOLS, default="")
    cmd.add_argument("--threads", type=int, default=0)


def commands(sub):
    from . import team
    from .qa_cli import run
    actions = sub.add_parser("hardware", help="review hardware and plan device handoffs").add_subparsers(required=True)
    inspect = actions.add_parser("inspect", help="print a local snapshot without contacting any peer")
    inspect.set_defaults(fn=run, operation=inspect_host, parameters=[])
    add = actions.add_parser("bind", help="replace a device snapshot and its optional workstation link")
    add.add_argument("device")
    add.add_argument("report")
    add.add_argument("--station")
    add.set_defaults(fn=run, operation=bind, parameters=["device", "report", "station"])
    remove = actions.add_parser("forget", help="remove the snapshot and workstation link")
    remove.add_argument("device")
    remove.set_defaults(fn=run, operation=forget, parameters=["device"])
    plan = actions.add_parser("plan", help="preview approved peers and reasons without dispatch")
    plan.add_argument("project")
    plan.add_argument("capability")
    flags(plan)
    for key in ("model", "pool"):
        plan.add_argument("--" + key, default="")
    for key in ("units", "gpus", "ram-gb"):
        plan.add_argument("--" + key, type=int, default=0)
    plan.set_defaults(fn=run, operation=team.hardware_plan, parameters=[
        "project", "capability", "model", "pool", "units", "gpus", "ram_gb", "system", "arch", "tool", "threads"])
