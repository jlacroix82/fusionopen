"""Owner-controlled capacity accounting and a read-only conversational pairing guide."""
from __future__ import annotations

import json
import re
import shlex
import time

from . import config, edge, hardware, ledger, onboarding, registry

LABEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,119}")


def integer(value, maximum=65536):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"expected a whole number from 0 through {maximum}")
    return value


def label(value, pattern=LABEL):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("invalid pool, capability or model name")
    return value


def spec(*, pool="", gpus=0, ram_gb=0, models=None):
    if models is None:
        models = []
    if not isinstance(models, list) or len(models) > 32:
        raise ValueError("expected a list of at most 32 models")
    return dict(pool=label(pool) if pool else "", gpus=integer(gpus), ram_gb=integer(ram_gb),
                models=sorted({label(m, MODEL) for m in models}))


def requirements(*, pool="", units=0, gpus=0, ram_gb=0, model="", return_mb=0, asset=None,
                 system="", arch="", threads=0, tool=""):
    if bool(pool) != bool(units):
        raise ValueError("specify both a pool and the number of units to reserve")
    return dict(pool=label(pool) if pool else "", units=integer(units), gpus=integer(gpus),
                ram_gb=integer(ram_gb), model=label(model, MODEL) if model else "",
                return_mb=integer(return_mb, 4096), asset=asset or None,
                **hardware.constraints(system=system, arch=arch, threads=threads, tool=tool))


def get(db, subject, *, device=False):
    query = "select spec from device_specs where device=?" if device else "select spec from handoff_specs where request=?"
    row = db.execute(query, (subject,)).fetchone()
    data = json.loads(row[0]) if row else (spec() if device else requirements())
    if device:
        portable = db.execute("select * from edge_profiles where device=?", (subject,)).fetchone()
        if portable:
            data["edge"] = onboarding.summary(portable)
        profile = db.execute("select station,data from hardware_profiles where device=?", (subject,)).fetchone()
        if profile:
            data.update(hardware=json.loads(profile["data"]), station=profile["station"])
            data["hardware_fresh"] = hardware.fresh(data["hardware"])
    return data


def _usage(db):
    used, batch = {}, {}
    for row in db.execute("""select s.spec from handoff_specs s join handoffs h on h.id=s.request
                            where h.state in ('reserved','running','uncertain')"""):
        need = json.loads(row[0])
        pool = need["pool"]
        used[pool] = used.get(pool, 0) + need["units"]
    batch.update(used)
    for pool, lane, units in db.execute("""select a.pool, d.lane, sum(a.units)
            from jobs j join allocations a on j.id=a.job join dispatch d on j.id=d.job
            where j.state in ('running','uncertain','deciding') group by a.pool,d.lane"""):
        used[pool] = used.get(pool, 0) + units
        if lane == "batch":
            batch[pool] = batch.get(pool, 0) + units
    return used, batch


def pools(db, now=None):
    from . import cluster
    used, batch = _usage(db)
    policies = cluster.limits(db, time.time() if now is None else now)
    rows = []
    for row in db.execute("select * from pools order by name"):
        p = dict(row)
        name = p["name"]
        p["used"] = used.get(name, 0)
        available = p["capacity"] - p["reserved"]
        if name in policies:
            p.update(policies[name])
            available = p["limit"] = min(p["limit"], available)
            p["batch_used"] = batch.get(name, 0)
            p["batch_free"] = max(0, min(available - p["used"],
                                        available - p["interactive"] - p["batch_used"]))
        p["free"] = max(0, available - p["used"])
        rows.append(p)
    return rows


def write_pool(db, name, capacity, reserved):
    if capacity < reserved + _usage(db)[0].get(name, 0):
        raise ValueError("active or externally reserved work exceeds capacity")
    db.execute("insert or replace into pools values(?,?,?)", (name, capacity, reserved))


def set_pool(name, capacity, reserved=0):
    label(name)
    integer(capacity)
    integer(reserved)
    with ledger.db(write=True) as db:
        rule = db.execute("select * from cluster_limits where name=?", (name,)).fetchone()
        if rule and not max(rule["day"], rule["night"], rule["interactive"]) <= capacity <= 128:
            raise ValueError("change the cluster policy before resizing this pool")
        write_pool(db, name, capacity, reserved)


def exclusion(device, need, capability):
    offered = device["spec"]
    if capability not in device["capabilities"]:
        return "capability not approved"
    if capability in edge.TASKS[1:] and "edge" not in offered:
        return "requires a portable worker"
    if offered["pool"] != need["pool"] and not (capability == "probe" and not need["pool"]):
        return "pool mismatch"
    if need["model"] and need["model"] not in offered["models"]:
        return "model not offered"
    return hardware.mismatch(offered, need)


def compatible(device, need, capability):
    return not exclusion(device, need, capability)


def room(db, need):
    if not need["pool"]:
        return True
    return any(p["name"] == need["pool"] and p.get("batch_free", p["free"]) >= need["units"] for p in pools(db))


def onboard(project="", role="", device_id="", model="", pool="", gpus=0, ram_gb=0,
            share_hardware=False, share_vitals=False):
    """Return one next question. No credentials, discovery, commands executed or approvals."""
    if role == "edge" and not device_id:
        projects = list(config.load().projects)
        if project and project not in projects:
            raise ValueError("choose a registered project")
        return {"ask": "Which project should the portable worker join?" if not project else
                       "Start with a connection test or include text and frame analysis?",
                "projects": projects, "offers": edge.TASKS,
                "next": "Use Network → Pair lightweight worker to download the script and create a single-use QR. "
                        "Keep the invitation and separate approval code out of chat."}
    map_roles, kinds = registry.choices()
    if role in map_roles:
        return {"ask": "Open Network → Map device. What type of device is it and which roles fit?",
                "types": kinds, "roles": map_roles, "access": "map only",
                "next": "Enter location and approval notes privately in the dashboard. "
                        "For a worker, pair separately and set availability on its approved entry."}
    projects = list(config.load().projects)
    if not project:
        return {"ask": "Map a device or pair a worker for a project?",
                "map_roles": map_roles, "projects": projects, "portable_role": "edge"}
    if project not in projects:
        raise ValueError("choose a registered project")
    roles = {"edge": "Pair a lightweight worker", "probe": "Test a connection", "check": "Test a matching local commit",
             "sync-check": "Receive a Git snapshot and run the local test command",
             "hermes": "Review a brief through the worker's Hermes CLI"}
    if not role:
        return {"ask": "What should the new device do?", "roles": roles}
    if role not in roles:
        raise ValueError("choose a supported role")
    endpoint = json.loads(ledger.kv_get("worker_endpoint") or "null")
    if not endpoint:
        return {"ask": "Start the private worker relay on the coordinator first."}
    if device_id:
        with ledger.db() as db:
            row = db.execute("select state,capabilities,created,last_seen,verified from devices where id=? and project=?",
                             (device_id, project)).fetchone()
            portable = db.execute("select * from edge_profiles where device=?", (device_id,)).fetchone()
        if not row or row["state"] == "revoked" or (row["state"] == "pending" and time.time()-row["created"] >= 600):
            return {"ask": "Start a fresh pairing with an unused profile name."}
        if role == "edge" and portable:
            role = "probe"
        if role not in json.loads(row["capabilities"]):
            raise ValueError("device does not offer that role")
        if row["state"] == "pending":
            return {"ask": "Check the device ID and capabilities in Inbox. Enter its code there within ten minutes. Keep the code out of chat."}
        if portable:
            return {"ask": "Run python fo-edge.py run on the device to check for one approved task.",
                    "edge": onboarding.summary(portable), "verified": bool(row["verified"])}
        if not row["last_seen"] or time.time()-row["last_seen"] >= 90:
            return {"ask": "Resume fo runner on the paired device with the same profile."}
        with ledger.db() as db:
            restriction = registry.block(db, device_id, role)
        if restriction:
            return {"ask": "Check this device's availability in Network → Device registry.",
                    "state": "restricted", "reason": restriction}
        return {"ask": "What should I draft for review?" if row["verified"] else "Use Network → Test, then release the probe in Inbox.",
                "state": "online", "verified": bool(row["verified"])}
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,119}", project):
        raise ValueError("use fo join manually for this project name")
    if role == "hermes" and not model:
        return {"ask": "Which model is configured for this device's Hermes CLI?"}
    info = spec(pool=pool, gpus=gpus, ram_gb=ram_gb, models=[model] if model else [])
    profile = re.sub("[^A-Za-z0-9_-]", "-", project)[:35] + "-" + role
    args = ["fo", "join", "--url", endpoint["url"], "--pin", endpoint["pin"], "--project", project,
            "--offer", "probe" if role == "probe" else "probe," + role, "--profile", profile]
    for key in ("pool", "gpus", "ram_gb"):
        if info[key]:
            args.extend(["--" + key.replace("_","-"), str(info[key])])
    if model:
        args.extend(["--model", model])
    if share_hardware:
        args.append("--share-hardware")
    if share_vitals:
        args.append("--share-vitals")
    return {"ask": "Run the command on the intended computer. Share only its device ID here.",
            "role": roles[role], "command": shlex.join(args),
            "resume": f"fo runner --profile {profile}" + (" --share-vitals" if share_vitals else ""),
            "caution": {"sync-check": "Only enroll trusted test hosts. The approved commit runs with local account privileges.",
                        "hermes": "The local Hermes provider can see the request and any shared note."}.get(role, "")}
