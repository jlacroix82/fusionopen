"""Owner-bounded work boards. Every reservation and successor uses the coordinator ledger."""
from __future__ import annotations

import json
import time
import uuid

from . import cluster, config, coordinator, director, fleet, ledger, scope, worktree
from .orchestrator import Plan

NOTES = ("observation", "suggestion", "failure", "question")


def _text(value, limit=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\0" in value:
        raise ValueError("invalid or empty studio text")
    value.encode("utf-8")
    return value.strip()


def _row(con, bid):
    from . import studio_quality
    row = con.execute("select * from studios where id=?", (bid,)).fetchone()
    if not row:
        raise ValueError("unknown studio")
    return dict(row, gate=studio_quality.gate(con, bid)) | {
        k: json.loads(row[k]) for k in ("files", "editors", "memory")}


def _items(con, bid):
    return [dict(r) | {k: json.loads(r[k]) for k in ("files", "requires")}
            for r in con.execute("""select i.*,t.worker test_author from studio_items i
                left join studio_test_authors t on t.item=i.id where studio=? order by i.rowid""", (bid,))]


def event(con, bid, kind, detail, *, item=None, job=None, target=None):
    con.execute("insert into studio_events(studio,at,kind,item,job,target,detail) values(?,?,?,?,?,?,?)",
                (bid, time.time(), kind, item, job, target, detail[:2000]))


def _roster(b):
    return b["editors"] + [b["reviewer"]] + ([b["scout"]] if b["scout"] else [])


def create(project, goal, criteria, files, editors, reviewer, *, scout=None, budget=8,
           parallel=2, minutes=60, memory=(), quality_report=None):
    cfg = config.load()
    p = cfg.projects.get(project)
    if not p or p.isolation != "worktree" or not (p.test or "").strip():
        raise ValueError("register a Git worktree project with a test command")
    if not isinstance(editors, list) or not editors or len(set(editors)) != len(editors) or len(editors) > 128:
        raise ValueError("choose 1–128 distinct editors")
    if not (all(type(n) is int for n in (parallel, budget, minutes))
            and 1 <= parallel <= 128 and 1 <= budget <= 256 and 1 <= minutes <= 1440):
        raise ValueError("choose 1–128 parallel edits, 1–256 attempts and 1–1440 minutes")
    files = scope.authorize(cfg, p, files)
    names = editors + [reviewer] + ([scout] if scout else [])
    grant = coordinator.fingerprint(cfg, p, names)
    if any(cfg.workers[n].type != "cli" for n in editors):
        raise ValueError("only CLI workers can edit")
    if len(set(names)) != len(names) or not all(director.eligible(cfg.workers[n]) for n in names[len(editors):]):
        raise ValueError("use distinct read-only reviewer and scout routes separate from editors")
    base = worktree.revision(p)
    bid = "studio-" + uuid.uuid4().hex[:12]
    width = min(len(editors), parallel, budget)
    with ledger.db(write=True) as con:
        if not isinstance(memory, (list, tuple)) or len(memory) > 8:
            raise ValueError("choose up to eight published project notes")
        notes = []
        for nid in memory:
            note = con.execute("""select id,summary,source from project_notes
                where id=? and project=? and state='published'""", (nid, project)).fetchone()
            if not note:
                raise ValueError("memory must be published for this project")
            notes.append(dict(note))
        con.execute("""insert into studios(id,project,goal,criteria,files,editors,reviewer,scout,scope,
            base,head,state,reason,created,budget,capacity,width,minutes,memory)
            values(?,?,?,?,?,?,?,?,?,?,?,'draft','',?,?,?,?,?,?)""",
            (bid, project, _text(goal), _text(criteria), json.dumps(files), json.dumps(editors),
             reviewer, scout, grant, base, base, time.time(), budget, width, width, minutes, json.dumps(notes)))
        event(con, bid, "created", f"Draft from {base}")
        if quality_report is not None:
            from . import studio_quality
            studio_quality.pin(con, bid, quality_report)
            event(con, bid, "quality.pinned", quality_report)
    return bid


def _key(text):
    return " ".join(text.casefold().split())


def insert(con, b, task, files, after=(), contest=None, *, test_author=None):
    task = _text(task)
    files = scope.paths(files)
    if not set(files) <= set(b["files"]):
        raise ValueError("file outside studio grant")
    items = _items(con, b["id"])
    if len(items) >= 256:
        raise ValueError("studio backlog full")
    if not isinstance(after, (list, tuple)) or not all(isinstance(a, str) for a in after):
        raise ValueError("specify prerequisite item IDs")
    after = sorted(set(after))
    if not set(after) <= {i["id"] for i in items}:
        raise ValueError("prerequisites must already exist on this board")
    contest = _text(contest, 80) if contest is not None else None
    if test_author is not None:
        authors = {i["test_author"] for i in items if i["test_author"]}
        if (test_author not in b["editors"] or b["deadline"] or contest
                or len(authors | {test_author}) >= len(b["editors"])):
            raise ValueError("reserve an approved test editor before starting and keep a separate implementation editor")
    for i in items:
        if bool(i["test_author"]) != bool(test_author) and set(files).intersection(i["files"]):
            raise ValueError("keep test-author files separate from implementation files")
        if contest and contest == i["contest"]:
            if (files, after) != (i["files"], i["requires"]) or i["state"] in ("integrated", "superseded"):
                raise ValueError("alternatives must share files and prerequisites in an open contest")
        elif _key(task) == _key(i["task"]):
            raise ValueError("duplicate task")
    iid = "item-" + uuid.uuid4().hex[:12]
    con.execute("""insert into studio_items(id,studio,task,files,requires,contest,state)
                   values(?,?,?,?,?,?,'waiting')""",
                (iid, b["id"], task, json.dumps(files), json.dumps(after), contest))
    if test_author:
        con.execute("insert into studio_test_authors values(?,?)", (iid, test_author))
        event(con, b["id"], "test.author", test_author, item=iid)
    event(con, b["id"], "posted", task, item=iid)
    return iid


def add(bid, task, files, *, after=(), contest=None, test_author=None):
    with ledger.db(write=True) as con:
        b = _row(con, bid)
        if b["state"] not in ("draft", "paused", "idle"):
            raise ValueError("pause the studio before changing its backlog")
        if con.execute("select 1 from swarms where board=? and state in ('running','paused')", (bid,)).fetchone():
            raise ValueError("finish the proposal round before changing the backlog")
        return insert(con, b, task, files, after, contest, test_author=test_author)


def note(bid, kind, detail, *, item=None, target=None):
    """An advisory channel. A peer cannot impersonate a check result or change grants."""
    if kind not in NOTES:
        raise ValueError("unknown note type")
    with ledger.db(write=True) as con:
        b = _row(con, bid)
        if target is not None and target not in _roster(b):
            raise ValueError("unknown recipient")
        if item is not None and item not in {i["id"] for i in _items(con, bid)}:
            raise ValueError("unknown item")
        event(con, bid, "peer." + kind, _text(detail), item=item, target=target)
    return {"recorded": True, "advisory": True}


def validate(cfg, b):
    p = cfg.projects.get(b["project"])
    if not p or coordinator.fingerprint(cfg, p, _roster(b)) != b["scope"]:
        raise ValueError("studio configuration changed")
    if worktree.revision(p) != b["base"]:
        raise ValueError("checkout base changed")
    return p


def _state(con, bid, state, reason):
    con.execute("update studios set state=?,reason=? where id=?", (state, reason, bid))
    event(con, bid, state, reason)


def pause(bid):
    with ledger.db(write=True) as con:
        if _row(con, bid)["state"] != "running":
            raise ValueError("studio is not running")
        _state(con, bid, "paused", "Owner paused dispatch")


def start(bid):
    cfg = config.load()
    with ledger.db(write=True) as con:
        b = _row(con, bid)
        if b["state"] not in ("draft", "paused", "idle"):
            raise ValueError("cannot start this studio")
        validate(cfg, b)
        if con.execute("select 1 from swarms where board=? and state in ('running','paused','draft')",
                       (bid,)).fetchone():
            raise ValueError("finish or close the separate proposal round before editing")
        if not b["scout"] and not _items(con, bid):
            raise ValueError("add an item or configure a scout")
        if b["deadline"] and b["deadline"] <= time.time():
            raise ValueError("studio expired")
        con.execute("update studios set deadline=coalesce(deadline,?) where id=?",
                    (time.time() + 60 * b["minutes"], bid))
        _state(con, bid, "running", "Owner enabled dispatch")
        fill(con, cfg, bid)


def retry(bid, item):
    with ledger.db(write=True) as con:
        b = _row(con, bid)
        if b["state"] not in ("paused", "idle") or not con.execute(
                """update studio_items set state='waiting',candidate=null,reason=''
                   where studio=? and id=? and state='held'""", (bid, item)).rowcount:
            raise ValueError("retry only held items on a paused or idle board")
        event(con, bid, "retry", "Owner requested a fresh attempt", item=item)


def expire(con):
    for (bid,) in con.execute("""select id from studios where state in ('running','paused','idle')
                                  and deadline<=?""", (time.time(),)).fetchall():
        _state(con, bid, "expired", "Time limit reached")
        con.execute("""update studio_items set state='held',reason='Time limit reached' where id in
            (select item from studio_jobs s join jobs j on j.id=s.job where s.studio=? and j.state='queued')""",
                    (bid,))
        con.execute("""update jobs set state='cancelled',note='Time limit reached' where state='queued'
                       and id in (select job from studio_jobs where studio=?)""", (bid,))


def _work(con, bid):
    return [dict(r) for r in con.execute("""select s.job,s.item,s.worker,s.role,j.state,j.heartbeat,
        j.base,j.revision,j.note,d.tokens,d.verified,d.claimed,r.branch,r.finished from studio_jobs s
        join jobs j on j.id=s.job join dispatch d on d.job=s.job left join runs r on r.id=s.job
        where s.studio=? order by s.rowid""", (bid,))]


def _snapshot(con, bid, limit=50):
    b = _row(con, bid)
    jobs = _work(con, bid)
    for j in jobs:
        if j["state"] == "running" and j["heartbeat"] < time.time() - coordinator.STALE:
            j["state"] = "uncertain"
    events = [dict(r) for r in con.execute("""select * from studio_events where studio=?
              order by seq desc limit ?""", (bid, limit))]
    from .desk import decisions
    return b | dict(items=_items(con, bid), jobs=jobs, events=events, decisions=decisions(con, b["project"], bid),
                    attempts=sum(j["role"] == "edit" for j in jobs),
                    tokens=(sum(j["tokens"] or 0 for j in jobs)
                            if any(j["tokens"] is not None for j in jobs) else None),
                    unmetered=sum(bool(j["finished"]) and j["tokens"] is None for j in jobs))


def _report(bid, limit=50):
    with ledger.db() as con:
        con.execute("begin")
        b = _snapshot(con, bid, max(1, min(limit, 500)))
        from . import collaboration, continuity, studio_quality, swarm, visual
        b["evaluation"] = collaboration.evaluation(con, bid)
        b["swarm"] = swarm.report(con, bid)
        b["library"] = continuity.library(con, bid)
        b["visual"] = visual.report(con, bid)
        b["quality"] = studio_quality.retrospective(con, b)
        return b


def report(bid, limit=50):
    from . import gpu
    b = _report(bid, limit)
    b["gpu_runs"] = gpu.history(bid, limit=8)
    del b["scope"]
    return b


def listing():
    with ledger.db() as con:
        return [dict(r) for r in con.execute("""select id,goal,project,state,reason,head,deadline from studios
                order by state='running' desc,created desc""")]


def claimed(con, rid):
    s = con.execute("select * from studio_jobs where job=?", (rid,)).fetchone()
    event(con, s["studio"], "claimed", f'{s["role"]} · {s["worker"]}', item=s["item"], job=rid)


def interrupt(con, rid):
    s = con.execute("select * from studio_jobs where job=?", (rid,)).fetchone()
    if s:
        if _row(con, s["studio"])["state"] != "expired":
            _state(con, s["studio"], "paused", "Assignment interrupted. Review before resuming.")
        con.execute("""update studio_items set state='held',reason='Assignment interrupted'
                    where id=? and state!='superseded'""", (s["item"],))
        event(con, s["studio"], "interrupted", s["worker"], job=rid, item=s["item"])


def _send(con, cfg, b, worker, role, item=None):
    project = cfg.projects[b["project"]]
    plan = Plan({"edit": "code", "review": "review", "scout": "ask"}[role],
                "studio", [worker], "standard", "studio", role)
    rid = coordinator.enqueue(con, project, plan, item["task"] if item else b["goal"],
                              coordinator.fingerprint(cfg, project, [worker]),
                              base=b["head"], lane="batch", cfg=cfg)
    iid = item["id"] if item else None
    con.execute("insert into studio_jobs values(?,?,?,?,?)", (rid, b["id"], iid, role, worker))
    if role == "edit":
        con.execute("update studio_items set state='editing',author=? where id=?", (worker, iid))
    elif role == "review":
        con.execute("update studio_items set state='reviewing' where id=?", (iid,))
    event(con, b["id"], "queued", f"{role} · {worker}", item=iid, job=rid)


def fill(con, cfg, bid):
    """Called in the same transaction as start or retirement. Reserve files before emitting jobs."""
    expire(con)
    b = _row(con, bid)
    if b["state"] != "running":
        return
    jobs = _work(con, bid)
    active = [j for j in jobs if j["state"] in (*coordinator.ACTIVE, "queued")]
    items = _items(con, bid)
    busy = {j["worker"] for j in active}
    checking = next((i for i in items if i["state"] == "candidate"), None)
    if checking and b["reviewer"] not in busy:
        _send(con, cfg, b, b["reviewer"], "review", checking)
        busy.add(b["reviewer"])

    used = [j["worker"] for j in jobs if j["role"] == "edit"]
    slots = min(b["budget"] - len(used), b["width"] - len(busy.intersection(b["editors"])))
    available = [n for n in b["editors"] if n not in busy]
    cooling = {r[0] for r in con.execute("select worker from cooldowns where until>?", (time.time(),))}
    pools = {p["name"]: p for p in fleet.pools(con)} if any(cfg.workers[n].pool for n in available) else {}
    elsewhere = {name for row in con.execute("select plan from jobs where state in ('running','uncertain','deciding')")
                 for name in json.loads(row["plan"])["workers"]}

    from . import collaboration
    test_authors = {i["test_author"] for i in items if i["test_author"]}
    performance = collaboration.editor_cost(con, bid, jobs, items) if collaboration.policy(con, bid) else {}

    def rank(name):
        route = cfg.workers[name]
        blocked = route.pool and cluster.blocked(pools, {route.pool: route.units}, "batch")
        return name in cooling, bool(blocked), name in elsewhere, performance.get(name, 0), used.count(name)

    reserved = [i for i in items if i["state"] in ("editing", "candidate", "reviewing")]
    complete = {i["id"] for i in items if i["state"] in ("integrated", "superseded")}
    waiting = {r[0] for r in con.execute(
        "select item from item_decisions where board=? and closed is null", (bid,))}
    for i in items:
        if i["id"] in waiting:
            continue
        if slots <= 0:
            break
        if i["state"] != "waiting" or not set(i["requires"]) <= complete:
            continue
        if any(set(i["files"]).intersection(r["files"]) and
               not (i["contest"] and i["contest"] == r["contest"]) for r in reserved):
            continue
        allowed = [i["test_author"]] if i["test_author"] else [e for e in b["editors"] if e not in test_authors]
        choices = [n for n in available if n in allowed and (n != i["author"] or len(allowed) == 1)]
        if not choices:
            continue
        worker = min(choices, key=rank)
        _send(con, cfg, b, worker, "edit", i)
        available.remove(worker)
        busy.add(worker)
        reserved.append(i)
        slots -= 1
    if (slots > 0 and b["scout"] and not b["scout_done"] and b["scout"] not in busy and
            b["discovered"] < b["budget"] and len(items) < 256):
        _send(con, cfg, b, b["scout"], "scout")
        con.execute("update studios set discovered=discovered+1 where id=?", (bid,))
    elif not busy:
        if slots > 0 and any(i["state"] == "waiting" and i["id"] in waiting for i in items):
            con.execute("update studios set reason='Waiting for a decision' where id=?", (bid,))
            return
        reason = "All items integrated" if len(complete) == len(items) and items else "No eligible work"
        if slots <= 0 and len(complete) < len(items):
            reason = "Edit budget exhausted"
        _state(con, bid, "idle", reason)
