"""A local daily digest. No model call, outbound notification or credential access."""
from __future__ import annotations

import json
import math
import time

from . import cluster, config, fleet, ledger


def report(hours=24, now=None):
    if type(hours) is not int or not 1 <= hours <= 168:
        raise ValueError("choose a time window of 1–168 hours")
    now = time.time() if now is None else now
    start = now - 3600 * hours
    prices = config.load().raw.get("cost_per_attempt_usd") or {}
    with ledger.db() as db:
        def rows(sql, *args):
            return [dict(r) for r in db.execute(sql, args)]
        calls = rows("""select worker,count(*) attempts,sum(1-ok) errors,
                        round(sum(max(0,finished-started))) seconds from attempts
                        where finished between ? and ? group by worker""", start, now)
        known, missing = 0, 0
        for row in calls:
            price = prices.get(row["worker"]) if isinstance(prices, dict) else None
            if type(price) in (int, float) and math.isfinite(price) and price >= 0:
                known += price * row["attempts"]
            else:
                missing += row["attempts"]
        remote = rows("""select d.name device,count(*) turns,round(sum(max(0,t.finished-t.launched))) seconds
                         from remote_turns t join devices d on d.id=t.device where t.launched is not null
                         and t.finished between ? and ? group by t.device""", start, now)
        return {
            "from": start, "through": now,
            "local_results": rows("""select id,project,status,substr(task,1,180) task from runs
                where finished between ? and ? order by finished desc limit 50""", start, now),
            "remote_results": rows("""select id,project,capability,state,substr(evidence,1,300) evidence
                from handoffs where updated between ? and ? order by updated desc limit 50""", start, now),
            "review": rows("""select id,project,status from runs where status in ('ready','blocked')"""),
            "attention": rows("""select id,project,state,substr(question,1,300) question from handoffs
                where state in ('draft','needs_input','review','uncertain','held')
                union all select id,project,state,null from jobs where state='uncertain'
                union all select id,project,state,null from project_notes where state='proposed'
                union all select id,project,state,null from devices where state='pending' and created>?
                union all select id,project,state,substr(proposal,1,300) from objectives
                where state in ('draft','attention') or proposal is not null""", now-600),
            "continuations": ledger.continuations(db, 25),
            "studios": rows("""select b.id,b.project,b.goal,b.state,b.reason,b.head,
                         count(i.id) items,coalesce(sum(i.state='integrated'),0) integrated,
                         coalesce(sum(i.state='held'),0) held from studios b
                         left join studio_items i on i.studio=b.id
                         where b.state in ('running','paused') or exists
                           (select 1 from studio_events e where e.studio=b.id and e.at between ? and ?)
                         group by b.id order by b.created desc limit 25""", start, now),
            "directors": rows("""select objective,job,revision,worker,disposition,created,
                              json_extract(decision,'$.assessment') assessment,
                              json_extract(evidence,'$.evaluation.matched') matched,
                              json_extract(evidence,'$.evaluation.total') graded from director_reviews
                              where created between ? and ? order by seq desc limit 25""", start, now),
            "queued": db.execute("""select (select count(*) from jobs where state='queued')+
                             (select count(*) from handoffs where state='queued')""").fetchone()[0],
            "outputs": rows("""select id,name,project,size,digest,revision from artifacts
                where kind!='source' and created between ? and ? order by created desc limit 30""", start, now),
            "last_hour": cluster.metrics(db, now), "pools": fleet.pools(db, now), "workers": calls, "peers": remote,
            "estimated_usd": round(known, 4) if calls and missing < sum(r["attempts"] for r in calls) else None,
            "unpriced_attempts": missing,
            "cost_basis": "Configured estimates for local attempts only. Peer provider charges are unknown."
        }


def daily(now=None):
    """Generate once after 07:00 coordinator local time, including a catch-up after restart."""
    now = time.time() if now is None else now
    local = time.localtime(now)
    if local.tm_hour < 7:
        return
    day = time.strftime("%Y-%m-%d", local)
    with ledger.db() as db:
        if db.execute("select 1 from briefings where day=?", (day,)).fetchone():
            return
    value = report(now=now)
    with ledger.db(write=True) as db:
        db.execute("insert or ignore into briefings values(?,?,?)", (day, now, json.dumps(value)))


def latest():
    with ledger.db() as db:
        row = db.execute("select * from briefings order by day desc limit 1").fetchone()
    return {"day": row["day"], "report": json.loads(row["report"])} if row else {}
