"""Coordinator-owned project memory, enrollment and capability handoffs.

Only the local owner can release work, approve notes or reset an uncertain run.
Device credentials never grant dashboard or MCP access.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import uuid

from . import artifacts, config, coordinator, edge, fleet, hardware, ledger, onboarding, registry, worktree

PAIR_SECONDS = 600
LEASE_SECONDS = 90
MAX_DEPTH = 3
MAX_TURNS = 12
TAG = re.compile(r"[a-z][a-z0-9_-]{0,39}")
DEVICE_FIELDS = "id,name,project,capabilities,state,created,last_seen,verified"


def _id(prefix):
    return prefix + "-" + uuid.uuid4().hex[:16]


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _text(value, limit=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\0" in value:
        raise ValueError(f"expected 1–{limit} characters")
    return value.strip()


def _tag(value):
    if not isinstance(value, str) or not TAG.fullmatch(value):
        raise ValueError("use a short lowercase capability like check or playtest")
    return value


def _project(name):
    project = config.load().projects.get(name)
    if not project:
        raise ValueError("unknown project")
    return project


def _event(db, project, subject, kind):
    db.execute("insert into team_events(project,subject,kind,created) values(?,?,?,?)",
               (project, subject, kind, time.time()))


def events(project, after=0):
    _project(project)
    with ledger.db() as db:
        return [dict(r) for r in db.execute("select * from team_events where project=? and seq>? "
                                            "order by seq limit 100", (project, after))]


def remember(project, summary, source, technical="", *, proposal=False):
    _project(project)
    nid = _id("note")
    state = "proposed" if proposal else "published"
    with ledger.db(write=True) as db:
        db.execute("insert into project_notes values (?,?,?,?,?,?,?,?)",
                   (nid, project, _text(summary, 800), _text(technical, 4000) if technical else "",
                    _text(source, 400), "agent" if proposal else "owner", state, time.time()))
        _event(db, project, nid, "memory." + state)
    return nid


def decide_note(nid, publish):
    if type(publish) is not bool:
        raise ValueError("choose publish or decline")
    state = "published" if publish else "declined"
    with ledger.db(write=True) as db:
        row = db.execute("select * from project_notes where id=? and state='proposed'", (nid,)).fetchone()
        if not row:
            raise ValueError("proposal already resolved or unknown")
        db.execute("update project_notes set state=? where id=?", (state, nid))
        _event(db, row["project"], nid, "memory." + state)


def brief(project, query="", limit=8):
    """Budget the default context. Full notes remain searchable and source attributed."""
    _project(project)
    limit = min(max(int(limit), 1), 40)
    with ledger.db() as db:
        notes = db.execute("""select * from project_notes where project=? and state='published'
            and instr(lower(summary||' '||technical||' '||source),lower(?))>0
            order by created desc limit ?""", (project, query, limit))
        data = [dict(r) for r in notes]
        goals = db.execute("select id,goal,state,cursor from objectives where project=? "
                           "order by created desc limit 10", (project,))
        return {"project": project, "notes": data, "objectives": [dict(g) for g in goals],
                "handoffs": [dict(r) for r in db.execute(
                    "select id,capability,need,state,question,evidence from handoffs "
                    "where project=? order by updated desc limit 10", (project,))]}


def enroll(name, project, capabilities, token, spec=None, *, invitation=None, benchmark=None):
    """The worker generates and keeps its credential. The owner confirms a separate short code."""
    name = _text(name, 80)
    project = _text(project, 120)
    if not isinstance(capabilities, list) or not 1 <= len(capabilities) <= 16:
        raise ValueError("provide 1–16 capabilities")
    tags = sorted({_tag(c) for c in capabilities})
    if spec is not None and not isinstance(spec, dict):
        raise ValueError("invalid pairing details")
    fields = dict(spec or {})
    profile = hardware.validate(fields.pop("hardware")) if "hardware" in fields else None
    details = fleet.spec(**fields)
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
        raise PermissionError("invalid credential")
    did, code, now = _id("device"), secrets.token_hex(5).upper(), time.time()
    with ledger.db(write=True) as db:
        db.execute("delete from devices where state='pending' and created<?", (now - PAIR_SECONDS,))
        if db.execute("select count(*) from devices where state='pending'").fetchone()[0] >= 50:
            raise ValueError("too many pending connections")
        if db.execute("select 1 from devices where secret_hash=?", (digest(token),)).fetchone():
            raise ValueError("already enrolled")
        db.execute("""insert into devices(id,name,project,capabilities,secret_hash,code_hash,created,state)
                      values(?,?,?,?,?,?,?,'pending')""",
                   (did, name, project, json.dumps(tags), digest(token), digest(code), now))
        db.execute("delete from device_specs where device not in (select id from devices)")
        db.execute("delete from hardware_profiles where device not in (select id from devices)")
        db.execute("delete from edge_profiles where device not in (select id from devices)")
        if invitation is not None:
            onboarding.redeem(db, did, project, tags, invitation, benchmark)
        db.execute("insert into device_specs values(?,?)", (did, json.dumps(details)))
        if profile:
            db.execute("insert into hardware_profiles values(?,null,?)", (did, json.dumps(profile)))
    return {"id": did, "code": code, "expires": now + PAIR_SECONDS}


def _device(db, did):
    row = db.execute(f"select {DEVICE_FIELDS} from devices where id=?", (did,)).fetchone()
    if not row:
        raise ValueError("unknown device")
    return dict(row) | {"capabilities": json.loads(row["capabilities"]), "spec": fleet.get(db, did, device=True)}


def approve(did, code):
    with ledger.db(write=True) as db:
        d = _device(db, did)
        _project(d["project"])
        changed = db.execute("""update devices set state='approved',code_hash=null
            where id=? and state='pending' and code_hash=? and created>?""",
                             (did, digest(_text(code, 20).upper()), time.time() - PAIR_SECONDS))
        if not changed.rowcount:
            raise ValueError("invalid, used or expired pairing code")
        _event(db, d["project"], did, "device.approved")


def _auth(db, token):
    d = db.execute("select * from devices where secret_hash=?", (digest(token),)).fetchone()
    if not d or d["state"] == "revoked":
        raise PermissionError("connection unavailable")
    if d["state"] == "pending":
        if d["created"] <= time.time() - PAIR_SECONDS:
            raise PermissionError("pairing expired")
        return None
    _project(d["project"])
    db.execute("update devices set last_seen=? where id=?", (time.time(), d["id"]))
    return _device(db, d["id"])


def _transition(db, row, state, **fields):
    fields.update(state=state, updated=time.time())
    db.execute("update handoffs set " + ",".join(k + "=?" for k in fields) + " where id=?",
               (*fields.values(), row["id"]))
    _event(db, row["project"], row["id"], "handoff." + state)


def _request(db, rid):
    row = db.execute("select * from handoffs where id=?", (rid,)).fetchone()
    if not row:
        raise ValueError("unknown handoff")
    return dict(row)


def _expire(db, device=None):
    now = time.time()
    rows = db.execute("""select * from remote_turns where state in ('reserved','running')
        and ((? is not null and device=?) or seen<=?)""", (device, device, now - LEASE_SECONDS)).fetchall()
    for turn in rows:
        r = _request(db, turn["request"])
        if turn["state"] == "reserved":
            _transition(db, r, "queued", turn=None)
            status = "expired"
        elif r["capability"] in edge.TASKS and db.execute(
                "select 1 from edge_profiles where device=?", (turn["device"],)).fetchone():
            # Only this worker's fixed, side-effect-free operations can be repeated.
            attempts = db.execute("""select count(*) from remote_turns where request=?
                                      and launched is not null""", (r["id"],)).fetchone()[0]
            if device or attempts >= onboarding.MAX_ATTEMPTS:
                _transition(db, r, "held", evidence="Portable worker disconnected. Review before retrying.")
            else:
                _transition(db, r, "queued", turn=None)
            status = "expired"
        else:
            _transition(db, r, "uncertain")
            status = "uncertain"
        db.execute("update remote_turns set state=?,finished=? where id=?", (status, now, turn["id"]))
        artifacts.discard_partial(db, turn["id"])


def revoke(did):
    with ledger.db(write=True) as db:
        d = _device(db, did)
        db.execute("update devices set state='revoked',code_hash=null where id=?", (did,))
        db.execute("delete from hardware_profiles where device=?", (did,))
        registry.forget(db, did)
        _expire(db, did)
        db.execute("delete from edge_profiles where device=?", (did,))
        _event(db, d["project"], did, "device.revoked")


def _insert(db, *, project, capability, need, criteria, revision, target=None, objective=None,
            parent=None, depth=0, key=None, request_hash=None, requirements=None):
    rid, now = _id("request"), time.time()
    spec = fleet.requirements(**(requirements or {}))
    if capability in edge.TASKS[1:]:
        edge.analyze(capability, need)
    if spec["return_mb"] or spec["asset"]:
        if capability != "sync-check":
            raise ValueError("file exchange requires sync-check")
        if spec["asset"] and artifacts.lookup(db, spec["asset"], project)["kind"] == "source":
            raise ValueError("source snapshots are private to their original handoff")
    if capability == "sync-check" and not revision:
        raise ValueError("sync-check requires a Git revision")
    if target:
        device = _device(db, target)
        if device["state"] != "approved" or device["project"] != project:
            raise ValueError("target lacks this project or capability")
        reason = fleet.exclusion(device, spec, capability)
        if reason:
            raise ValueError("target lacks this project or capability: " + reason)
    if objective and not db.execute("select 1 from objectives where id=? and project=?",
                                    (objective, project)).fetchone():
        raise ValueError("objective must belong to this project")
    db.execute("""insert into handoffs(id,request_key,request_hash,project,capability,need,criteria,revision,
                  target,objective,parent,depth,created,updated,state) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'draft')""",
               (rid, key, request_hash, project, _tag(capability), _text(need), _text(criteria), revision,
                target, objective, parent, depth, now, now))
    db.execute("insert into handoff_specs values(?,?)", (rid, json.dumps(spec)))
    _event(db, project, rid, "handoff.draft")
    return rid


def draft(project, capability, need, criteria, *, target=None, objective=None, request_key=None, run_id=None,
          requirements=None):
    p = _project(project)
    if request_key is not None:
        request_key = _text(request_key, 200)
    normalized = fleet.requirements(**(requirements or {}))
    signature = [project, capability, _text(need), _text(criteria), target or None, objective or None, run_id or None]
    if normalized != fleet.requirements():
        signature.append(normalized)
    fingerprint = digest(json.dumps(signature, sort_keys=True))
    with ledger.db(write=True) as db:
        if request_key:
            prior = db.execute("select * from handoffs where request_key=?", (request_key,)).fetchone()
            if prior:
                if prior["request_hash"] != fingerprint:
                    raise ValueError("request key already used")
                return prior["id"]
        if run_id:
            row = db.execute("""select j.revision from jobs j join runs r on r.id=j.id
                                where j.id=? and j.project=? and j.state='done'
                                and r.status in ('ready','checkpoint','merged')""",
                             (run_id, project)).fetchone()
            if row and row["revision"]:
                revision = worktree.revision(p, row["revision"])
            else:
                ready = db.execute("select branch from runs where id=? and project=? and status='ready'",
                                   (run_id, project)).fetchone()
                if not ready or not ready["branch"] or not ready["branch"].startswith("fo/"):
                    raise ValueError("a saved checkpoint or ready branch in this project is required")
                revision = worktree.revision(p, ready["branch"])
        else:
            revision = worktree.revision(p) if p.isolation == "worktree" else None
        return _insert(db, project=project, capability=capability, need=need, criteria=criteria,
                       revision=revision, target=target or None, objective=objective or None, key=request_key,
                       request_hash=fingerprint, requirements=requirements)


def read(rid):
    with ledger.db(write=True) as db:
        _expire(db)
        r = _request(db, rid)
        r.pop("request_key")
        r.pop("request_hash")
        r["requirements"] = fleet.get(db, rid)
        r["files"] = [dict(x) for x in db.execute("select * from artifacts where request=?", (rid,))]
        r["turns"] = [dict(t) for t in db.execute(
            "select id,device,state,reserved,launched,finished,report from remote_turns where request=? "
            "order by reserved", (rid,))]
        return r


def decide(rid, action, answer="", note_id=None):
    """Local owner transitions. A reviewed child can resume only the worker that asked."""
    prepared = None
    if action == "release":
        with ledger.db() as db:
            preview = _request(db, rid)
        if preview["state"] == "draft" and preview["capability"] == "sync-check":
            prepared = artifacts.prepare_source(preview)
    with ledger.db(write=True) as db:
        _expire(db)
        r = _request(db, rid)
        state = r["state"]
        if state == "draft" and action == "release":
            _project(r["project"])
            spec = fleet.get(db, rid)
            if spec["pool"] and not any(p["name"] == spec["pool"] and p["capacity"] >= spec["units"]
                                        for p in fleet.pools(db)):
                raise ValueError("configure a pool with enough total capacity first")
            if r["capability"] == "sync-check":
                if not prepared or preview["updated"] != r["updated"]:
                    raise ValueError("draft changed, refresh and review again")
                spec["source"] = artifacts.attach_source(db, r, prepared)
                db.execute("update handoff_specs set spec=? where request=?", (json.dumps(spec), rid))
            note = None
            if note_id:
                if r["capability"] in edge.TASKS[1:]:
                    raise ValueError("portable workers do not receive project notes")
                row = db.execute("""select id,summary,technical,source from project_notes
                    where id=? and project=? and state='published'""", (note_id, r["project"])).fetchone()
                if not row:
                    raise ValueError("choose published memory in this project")
                note = json.dumps(dict(row))
            _transition(db, r, "queued", context=note)
        elif state == "needs_input" and action == "answer":
            _transition(db, r, "queued", answer=_text(answer))
        elif state in ("held", "uncertain") and action == "confirm-retry":
            # Explicit reconciliation only. Keep the original audience, context and revision.
            _transition(db, r, "queued", turn=None)
        elif state in ("held", "uncertain", "needs_input", "queued") and action == "confirm-reroute":
            # Require fresh release before widening access. Never forward an answer or shared note.
            spec = fleet.get(db, rid)
            spec.pop("source", None)
            spec["asset"] = None
            db.execute("update handoff_specs set spec=? where request=?", (json.dumps(spec), rid))
            _transition(db, r, "draft", turn=None, target=None, resume_device=None, question=None,
                        answer=None, context=None, evidence=None)
        elif (state == "review" and action == "accept") or (
                state in ("draft", "queued", "needs_input", "held", "uncertain", "review")
                and action == "decline"):
            accepted = action == "accept"
            _transition(db, r, "complete" if accepted else "declined")
            if r["parent"]:
                parent = _request(db, r["parent"])
                if parent["state"] != "waiting":
                    raise ValueError("parent is no longer waiting")
                if accepted:
                    _transition(db, parent, "queued", answer=r["evidence"])
                else:
                    _transition(db, parent, "needs_input",
                                question="Peer request declined. How should I proceed?", answer=None)
        else:
            raise ValueError("decision unavailable in current state")


def _blocked(db, r):
    return coordinator._paused(db) or (r["objective"] and not db.execute(
        "select 1 from objectives where id=? and paused=0", (r["objective"],)).fetchone())


def _busy(db, did):
    return db.execute("""select 1 from remote_turns t join handoffs h on h.turn=t.id
                         where t.device=? and h.state in ('reserved','running','uncertain')""",
                      (did,)).fetchone()


def _reserve(db, device):
    did = device["id"]
    if _busy(db, did):
        return {"state": "busy"}
    if coordinator._paused(db):
        return {"state": "paused"}
    rows = db.execute("""select * from handoffs where project=? and state='queued'
        and (target is null or target=?) and (resume_device is null or resume_device=?)
        order by updated,id""", (device["project"], did, did))
    for r in rows:
        spec = fleet.get(db, r["id"])
        if (not fleet.compatible(device, spec, r["capability"]) or _blocked(db, r)
                or registry.block(db, did, r["capability"])
                or not fleet.room(db, spec)):
            continue
        count = db.execute("select count(*) from remote_turns where request=? and launched is not null",
                           (r["id"],)).fetchone()[0]
        if count >= MAX_TURNS:
            _transition(db, r, "held", evidence="Turn limit reached. Start a new request.")
            continue
        turn, lease, now = _id("turn"), secrets.token_hex(32), time.time()
        db.execute("""insert into remote_turns(id,request,device,lease_hash,state,reserved,seen)
            values(?,?,?,?,'reserved',?,?)""", (turn, r["id"], did, digest(lease), now, now))
        _transition(db, r, "reserved", turn=turn)
        if "edge" in device["spec"]:
            task = {k: r[k] for k in ("id", "project", "capability", "revision")}
            if r["capability"] != "probe":
                task["need"] = r["need"]
            return {"state": "reserved", "turn": turn, "lease": lease, "task": task}
        task = {k: r[k] for k in ("id", "project", "capability", "need", "criteria", "revision",
                                   "question", "answer", "parent", "depth")}
        task["memory"] = json.loads(r["context"]) if r["context"] else None
        task["requirements"] = spec
        task["files"] = {k: artifacts.lookup(db, spec[k], r["project"]) for k in ("source", "asset")
                         if spec.get(k)}
        return {"state": "reserved", "turn": turn, "lease": lease, "task": task}
    return {"state": "idle"}


def proof(task, turn):
    return digest("|".join((task["id"], turn, task["revision"] or "")))


def _finish(db, d, r, turn, report, receipt):
    outcome = report.get("outcome")
    if "edge" in d["spec"]:
        if set(report) != {"outcome", "evidence"} or outcome not in ("done", "failed"):
            raise ValueError("unexpected portable worker report")
        if outcome == "done" and r["capability"] != "probe":
            if report["evidence"] != edge.analyze(r["capability"], r["need"]):
                raise ValueError("portable worker result differs from the released input")
    evidence = _text(report.get("evidence"), 4000) if report.get("evidence") else None
    if outcome in ("done", "failed") and evidence:
        if outcome == "done" and r["capability"] == "probe":
            if evidence != proof(r, turn["id"]):
                raise ValueError("incorrect round-trip receipt")
            db.execute("update devices set verified=? where id=?", (time.time(), d["id"]))
        if outcome == "done" and r["capability"] == "sync-check":
            if r["revision"] not in evidence:
                raise ValueError("report must identify the approved revision")
            if fleet.get(db, r["id"])["return_mb"] and not db.execute(
                    "select 1 from artifacts where turn=? and revision=?", (turn["id"], r["revision"])).fetchone():
                raise ValueError("expected a verified result file for this turn")
        _transition(db, r, "review" if outcome == "done" else "held", evidence=evidence)
    elif outcome == "needs_input":
        _transition(db, r, "needs_input", question=_text(report.get("question")), answer=None,
                    resume_device=d["id"], evidence=evidence)
    elif outcome == "handoff" and r["depth"] < MAX_DEPTH:
        child = _insert(db, project=r["project"], revision=r["revision"], objective=r["objective"],
                        parent=r["id"], depth=r["depth"] + 1, capability=report.get("capability"),
                        need=report.get("need"), criteria=report.get("criteria"))
        _transition(db, r, "waiting", question="Waiting for " + child, answer=None,
                    resume_device=d["id"], evidence=evidence)
    else:
        raise ValueError("invalid outcome, missing evidence or delegation limit reached")
    artifacts.discard_partial(db, turn["id"])
    db.execute("update remote_turns set state=?,finished=?,receipt=?,report=? where id=?",
               (outcome, time.time(), receipt, json.dumps(report), turn["id"]))


def exchange(token, op, *, turn=None, lease=None, report=None, **payload):
    """Only authenticated devices can reserve, launch, renew or finish their own turn."""
    with ledger.db(write=True) as db:
        d = _auth(db, token)
        if not d:
            return {"state": "pending"}
        if op in ("poll", "launch") and "vitals" in payload:
            registry.record(db, d["id"], payload["vitals"], "runner")
        _expire(db)
        if op in ("edge-sleep", "edge-benchmark"):
            if "edge" not in d["spec"] or _busy(db, d["id"]):
                raise PermissionError("requires an idle portable worker")
            if op == "edge-sleep":
                onboarding.sleep(db, d["id"], payload["seconds"])
            else:
                onboarding.publish(db, d["id"], payload["benchmark"])
            return {"state": "received"}
        if op == "poll":
            if "edge" in d["spec"]:
                db.execute("update edge_profiles set sleeping=0,next_wake=null where device=?", (d["id"],))
            return _reserve(db, d)
        if not isinstance(turn, str):
            raise ValueError("missing turn")
        t = db.execute("select * from remote_turns where id=? and device=? and lease_hash=?",
                       (turn, d["id"], digest(_text(lease, 64)))).fetchone()
        if not t:
            raise PermissionError("unknown turn")
        r = _request(db, t["request"])
        if op == "finish":
            if not isinstance(report, dict) or len(json.dumps(report)) > 48000:
                raise ValueError("invalid result")
            receipt = digest(json.dumps(report, sort_keys=True))
            if t["receipt"] == receipt:
                return {"state": "received"}
        if r["turn"] != turn or t["state"] not in ("reserved", "running"):
            return {"state": "expired"}
        if t["state"] == "running" and op in ("chunk", "upload"):
            if r["capability"] != "sync-check":
                raise PermissionError("no transfer permission")
            spec = fleet.get(db, r["id"])
            if op == "chunk":
                return artifacts.chunk(db, r, spec, **payload)
            return artifacts.upload(db, r, spec, turn, **payload)
        now = time.time()
        if op == "launch" and t["state"] == "reserved":
            if (_blocked(db, r) or registry.block(db, d["id"], r["capability"])
                    or not fleet.compatible(d, fleet.get(db, r["id"]), r["capability"])):
                db.execute("update remote_turns set state='expired',finished=? where id=?", (now, turn))
                _transition(db, r, "queued", turn=None)
                return {"state": "paused"}
            db.execute("update remote_turns set state='running',launched=?,seen=? where id=?", (now, now, turn))
            _transition(db, r, "running")
        elif op == "pulse" and t["state"] == "running":
            db.execute("update remote_turns set seen=? where id=?", (now, turn))
        elif op == "finish" and t["state"] == "running":
            _finish(db, d, r, t, report, receipt)
            return {"state": "received"}
        else:
            raise ValueError("unexpected operation for this turn")
        return {"state": "running"}


def hardware_plan(project, capability, **requirements):
    """Read-only. The poller uses the same restrictions and honors any explicit device pin."""
    _project(project)
    _tag(capability)
    need = fleet.requirements(**requirements)
    rows = []
    with ledger.db() as db:
        db.execute("begin")
        paused, room = coordinator._paused(db), fleet.room(db, need)
        now = time.time()
        for did, in db.execute("select id from devices where project=? and state='approved' order by id", (project,)):
            d = _device(db, did)
            sleeping = d["spec"].get("edge", {}).get("sleeping")
            online = bool(not sleeping and d["last_seen"] and 0 <= now - d["last_seen"] < LEASE_SECONDS)
            busy = _busy(db, did)
            last = db.execute("""select max(h.updated) from handoffs h join remote_turns t on h.turn=t.id
                                 where t.device=? and h.capability=? and h.state='complete' and t.state='done'""",
                              (did, capability)).fetchone()[0]
            reason = fleet.exclusion(d, need, capability) or registry.block(db, did, capability) or (
                "dispatch paused" if paused else "sleeping" if sleeping else "offline" if not online else "busy" if busy else
                "pool full" if not room else "eligible")
            rows.append(dict(id=did, name=d["name"], spec=d["spec"], capabilities=d["capabilities"],
                             online=online, reason=reason, last_accepted=last, verified=bool(d["verified"])))
    eligible = [r for r in rows if r["reason"] == "eligible"]
    def rank(row):
        timings = row["spec"].get("edge", {}).get("microseconds") or {}
        return row["last_accepted"] or 0, row["verified"], -timings.get(capability, 10_000_001)

    best = max(eligible, key=rank, default=None)
    deferred = max((r for r in rows if r["reason"] == "sleeping"), key=rank, default=None)
    return dict(project=project, capability=capability, requirements=need, advisory=True,
                on_wake=deferred["id"] if deferred else None,
                recommended=best["id"] if best else None, devices=rows)


def snapshot():
    with ledger.db(write=True) as db:
        _expire(db)
        now = time.time()
        devices = []
        for row in db.execute(f"""select {DEVICE_FIELDS} from devices where state='approved'
                or (state='pending' and created>?) order by created desc""", (now - PAIR_SECONDS,)):
            d = dict(row)
            d["capabilities"] = json.loads(d["capabilities"])
            d["spec"] = fleet.get(db, d["id"], device=True)
            d["online"] = bool(not d["spec"].get("edge", {}).get("sleeping")
                               and d["last_seen"] and 0 <= now - d["last_seen"] < LEASE_SECONDS)
            usage = db.execute("""select count(launched) as turns,
                sum(case when launched is not null then coalesce(finished,?)-launched else 0 end) as seconds,
                max(case when state in ('reserved','running') then request end) as active
                from remote_turns where device=?""", (now, d["id"])).fetchone()
            devices.append(d | dict(usage))
        tasks = [dict(row) for row in db.execute("""select id,project,capability,state,need,criteria,
            target,resume_device,revision,question,answer,evidence,objective,parent,updated,turn
            from handoffs where state not in ('complete','declined') order by updated desc""")]
        recent = [dict(row) for row in db.execute("""select id,project,need,capability,state,updated
            from handoffs where state in ('complete','declined') order by updated desc limit 20""")]
        notes = [dict(row) for row in db.execute(
            "select * from project_notes where state='proposed' order by created desc")]
        for task in tasks:
            req = task["requirements"] = fleet.get(db, task["id"])
            if task["state"] == "queued":
                matches = [d for d in devices if d["project"] == task["project"] and d["state"] == "approved"
                           and (task["resume_device"] or task["target"] or d["id"]) == d["id"]
                           and fleet.compatible(d, req, task["capability"])]
                available = [d for d in matches if not registry.block(db, d["id"], task["capability"])]
                task["waiting_for"] = ("dispatch resumed" if _blocked(db, task) else
                                       "pool capacity" if not fleet.room(db, req) else
                                       "matching device" if not matches else
                                       "device policy or fresh status" if not available else
                                       "next worker wake" if all(d["spec"].get("edge", {}).get("sleeping")
                                                                 for d in available) else
                                       "free online worker" if not any(d["online"] and not d["active"] for d in available)
                                       else "worker poll")
        return {"devices": devices, "requests": tasks, "recent": recent, "proposals": notes, "pools": fleet.pools(db),
                "paused": coordinator._paused(db),
                "cursor": db.execute("select coalesce(max(seq),0) from team_events").fetchone()[0]}
