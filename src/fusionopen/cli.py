"""`fo` command line."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import features
from . import (assessment, audit, config, coordinator, director, engine, evidence,
               ledger, objectives, policy, scope, worktree)
from .adapters import cli_agent
from .orchestrator import make_plan


def _cfg() -> config.Config:
    return config.load()


def cmd_init(a):
    h = config.init_home(force=a.force)
    print(f"FusionOpen home: {h}\nEdit {h / 'config.yaml'} to enable workers, then `fo doctor`.")


def cmd_doctor(a):
    cfg = _cfg()
    print(f"home: {config.home()}\norchestrator: {cfg.orchestrator}\n")
    for n, w in cfg.workers.items():
        state = "on " if w.enabled else "off"
        if w.type == "cli":
            inst = "installed" if cli_agent.is_installed(w) else "NOT INSTALLED"
            prof = w.profile_dir
            if not cli_agent.uses_profile(w):
                signed = "uses the CLI's own sign-in"
            elif prof.exists() and any(prof.iterdir()):
                signed = "profile ready"
            else:
                signed = "no sign-in yet (fo auth " + n + ")"
            extra = f"{inst}, {signed}" if w.preset != "opencode" else inst
            if w.transport == "acp":
                extra += ", " + _acp_status(w, a) if cli_agent.is_installed(w) else ", transport acp"
        else:
            prov = cfg.providers.get(w.provider, {})
            env = prov.get("api_key_env")
            extra = f"{w.provider}/{w.model}, " + (("key set" if os.environ.get(env) else f"{env} not set") if env else "no key needed")
            if prov.get("api_key_file"):
                extra = f"{w.provider}/{w.model}, credential file configured"
        if w.pool:
            extra += f", {w.units} slot(s) in {w.pool}"
        cool = " (cooling down)" if ledger.cooling(n) else ""
        print(f"[{state}] {n:18} {w.type:3} {w.tier:6} {extra}{cool}")
    print(f"\nprojects: {', '.join(cfg.projects) or 'none yet (fo project add <folder>)'}")
    if getattr(a, "no_probe", False):
        return
    from .probe import probe_all
    results = probe_all(cfg, include_remote=getattr(a, "remote", False))
    if results:
        print("\nendpoints (reachable, models, chat, tool calling):")
        for r in results:
            print("  " + r.line())


def _acp_status(w, a) -> str:
    if getattr(a, "no_probe", False):
        return "transport acp"
    from .adapters.acp_client import handshake
    ok, detail = handshake(w)
    return detail if ok else "transport acp: " + detail


def cmd_probe(a):
    from .probe import probe
    cfg = _cfg()
    names = [a.provider] if a.provider else list(cfg.providers)
    for n in names:
        if n not in cfg.providers:
            sys.exit(f"unknown provider {n}")
        print(probe(cfg, n, model=a.model).line())


def cmd_auth(a):
    cfg = _cfg()
    w = cfg.workers.get(a.worker)
    if not w or w.type != "cli":
        sys.exit(f"{a.worker} is not a cli worker")
    cmd = cli_agent.login_command(w)
    if not cmd:
        sys.exit(f"no login command known for {a.worker}; set `login:` for it in config.yaml")
    print(f"Signing in with the official {cmd[0]} CLI, profile {w.profile_dir}.\n"
          "FusionOpen never reads the token; the CLI keeps it in that folder.\n"
          )
    resolved = cli_agent.resolve(cmd)
    if resolved is None:
        sys.exit(f"{cmd[0]} is not installed or not on PATH")
    subprocess.run(resolved, env=cli_agent.build_env(w))


def cmd_project(a):
    projects = config.load_projects()
    if a.action == "list":
        for n, p in projects.items():
            print(f"{n:20} {p.path}  test={p.test or '-'} workers={p.workers or 'all'} effort={p.effort or 'default'}")
        if not projects:
            print("no projects yet: fo project add <folder>")
        return
    if a.action == "remove":
        projects.pop(a.name, None)
        config.save_projects(projects)
        return
    path = Path(a.path).expanduser().resolve()
    if not path.is_dir():
        sys.exit(f"{path} is not a folder")
    name = a.name or path.name
    pol = None
    if a.auto_merge:
        pol = {"auto_merge": {"enabled": True}}
        if a.reviewer:
            pol["auto_merge"]["reviewer"] = a.reviewer
    projects[name] = config.Project(name=name, path=path, test=a.test,
                                    workers=a.workers.split(",") if a.workers else None,
                                    effort=a.effort, isolation="worktree" if worktree.is_git_repo(path) else "none",
                                    policy=pol)
    config.save_projects(projects)
    iso = "per-run git worktrees" if projects[name].isolation == "worktree" else "edits in place (not a git repo)"
    print(f"registered {name} -> {path} ({iso})")
    if not (path / "AGENTS.md").exists():
        print("tip: add an AGENTS.md there; every agent reads the same project rules.")


def _resolve_project(cfg, name: str | None):
    if name:
        if name not in cfg.projects:
            sys.exit(f"unknown project {name}; see fo project list")
        return cfg.projects[name]
    cwd = Path.cwd().resolve()
    for p in cfg.projects.values():
        if cwd == p.path or p.path in cwd.parents:
            return p
    return None


def cmd_run(a):
    cfg = _cfg()
    project = _resolve_project(cfg, a.project)
    if a.enqueue and not a.dry_run:
        print(coordinator.request(cfg, a.task, project.name if project else None, effort=a.effort,
                                  pattern=a.pattern, workers=a.workers.split(",") if a.workers else None,
                                  orchestrator=a.orchestrator, key=a.key, priority=a.priority, lane=a.lane))
        return
    plan = make_plan(cfg, a.task, project, effort=a.effort, pattern=a.pattern,
                     workers=a.workers.split(",") if a.workers else None, orchestrator=a.orchestrator)
    print(f"plan: {plan.kind} / {plan.pattern} via {plan.orchestrator}: {' -> '.join(plan.workers)}")
    if plan.reason:
        print(f"      {plan.reason}")
    for n, why in plan.skipped.items():
        print(f"      skipped {n}: {why}")
    if a.dry_run:
        return
    if plan.kind == "code" and project is None:
        sys.exit("code tasks need a project: pass --project or run inside a registered folder")
    out = coordinator.run_now(cfg, plan, project, a.task, lane=a.lane)
    print(f"\nrun {out.run_id}: {out.status}" + (f" by {out.winner}" if out.winner else ""))
    if out.branch and out.status in ("ready", "blocked"):
        print(f"branch {out.branch}\n  review: fo diff {out.run_id}\n  merge:  fo accept {out.run_id}\n  drop:   fo discard {out.run_id}")
    print("\n" + out.summary[-3000:])


def cmd_evaluate(a):
    import json
    from .evaluation import compare
    try:
        report = json.loads(Path(a.report).read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ValueError(str(exc)) from exc
    print(ledger.dumps(compare(report, min_cases=a.min_cases, max_slowdown=a.max_slowdown)))


def cmd_coordinator(a):
    if a.once:
        if job := coordinator.claim():
            print(ledger.dumps(coordinator.perform(job).__dict__))
        else:
            print("No eligible work")
        return
    print("FusionOpen coordinator running. Ctrl+C to stop.")
    try:
        coordinator.Runner().run()
    except KeyboardInterrupt:
        pass


def cmd_cluster(a):
    from . import cluster, loopback
    if a.action == "set":
        cluster.configure(a.name, a.capacity, a.day, a.night, interactive=a.interactive,
                          night_start=a.night_start, night_end=a.night_end, reserved=a.reserved, ttl=a.ttl)
    elif a.action == "report":
        cluster.report(a.name, a.available)
    elif a.action == "sample":
        loopback.sample(a.name, a.worker, metrics=a.metrics)
    print(ledger.dumps(cluster.status()))


def cmd_queue(a):
    if a.pause or a.resume:
        coordinator.pause(a.pause)
    elif a.cancel:
        coordinator.cancel(a.cancel)
    elif a.confirm_stopped:
        coordinator.retire(a.confirm_stopped)
    print(ledger.dumps(coordinator.get(a.id) if a.id else coordinator.snapshot()))


def cmd_evidence(a):
    if a.operation == "register":
        result = evidence.register(a.name, a.folder, a.format, a.local_frames)
    elif a.operation == "status":
        result = evidence.status(a.name) if a.name else {"experiments": evidence.names()}
    elif a.operation == "verify":
        result = evidence.verify(a.name, a.build)
    elif a.operation == "visual":
        result = evidence.visual(a.name, a.build)
    elif a.operation == "compare":
        result = evidence.compare(a.name, a.baseline, a.candidate)
    elif a.operation == "challenge":
        result = assessment.challenge(a.name, a.baseline, a.candidate, evidence.decode(a.claims))
    elif a.operation == "propose":
        result = assessment.propose(a.name, a.build, a.hypothesis, a.change, a.metric, a.target,
                                    evidence.decode(a.guardrails))
    else:
        result = {"job": assessment.start(a.objective, a.name, a.baseline, a.candidate, a.file, a.minutes,
                                           a.challenge, a.frame)}
    print(ledger.dumps(result))


def evidence_commands(sub):
    parent = sub.add_parser("evidence", help="verify, compare and evaluate saved experiments")
    commands = parent.add_subparsers(dest="operation", required=True)
    for op in ("register", "status", "verify", "visual", "compare", "challenge", "propose", "evaluate"):
        p = commands.add_parser(op)
        p.set_defaults(fn=cmd_evidence)
        p.add_argument("name", nargs="?" if op == "status" else None)
        if op == "register":
            p.add_argument("folder")
            p.add_argument("--format", choices=("portable", "godot-race"), default="portable")
            p.add_argument("--local-frames", action="store_true", help="allow dashboard and loopback frame review")
        if op in ("verify", "visual", "propose"):
            p.add_argument("build", type=int)
        if op in ("compare", "challenge", "evaluate"):
            p.add_argument("baseline", type=int)
            p.add_argument("candidate", type=int)
        if op == "challenge":
            p.add_argument("--claims", required=True, help="JSON object mapping candidate metrics to numbers")
        if op == "propose":
            for field in ("hypothesis", "change", "metric", "guardrails"):
                p.add_argument("--" + field, required=True)
            p.add_argument("--target", required=True, type=float)
        if op == "evaluate":
            p.add_argument("--objective", required=True, help="owner-approved director draft for observation only")
            p.add_argument("--file", required=True, action="append", help="permitted recommendation path, repeatable")
            p.add_argument("--minutes", type=int, default=30)
            p.add_argument("--challenge", metavar="ID", help="prior evaluated objective for a second opinion")
            p.add_argument("--frame", type=int, help="zero-based frame for a loopback API director")


def cmd_objective(a):
    if a.followup_file and a.action not in ("start", "observe"):
        raise ValueError("use --followup-file when starting or observing")
    if a.visual and a.action != "start":
        raise ValueError("--visual requires start")
    if (a.allow_file or a.revision or a.run_id) and a.action != "correct":
        raise ValueError("only correct takes --allow-file, --revision and --run-id")
    if a.action == "list":
        print(ledger.dumps(objectives.listing()))
    elif a.action == "create":
        if not (a.goal and a.criteria and a.project and (a.step or a.mode == "director") and a.lead):
            raise ValueError("create needs --goal, -p, --criteria, --lead and either --step or --mode director")
        print(objectives.create(goal=a.goal, project=a.project, criteria=a.criteria, steps=a.step or [],
                                lead=a.lead, partner=a.partner, reviewer=a.reviewer, budget=a.budget,
                                mode=a.mode, priority=a.priority, request_key=a.key, planner=a.planner))
    elif not a.id:
        raise ValueError("provide an objective id")
    elif a.action == "start":
        print(objectives.start(a.id, a.extra_steps, a.minutes, followup_files=a.followup_file, visual=a.visual))
    elif a.action == "observe":
        raw = sys.stdin.read(8193)
        if len(raw) > 8192:
            raise ValueError("measurement record too large")
        evidence = director.signals(json.loads(raw, object_pairs_hook=scope._unique))
        print(objectives.start(a.id, minutes=a.minutes, followup_files=a.followup_file, observation=evidence))
    elif a.action == "decisions":
        print(ledger.dumps(director.report(a.id)))
    elif a.action == "correct":
        print(objectives.correct(a.id, a.run_id, a.revision, a.allow_file))
    elif a.action == "handoff":
        for filename, body in objectives.handoff(a.id).items():
            print(f"\n--- {filename} ---\n{body}")
    elif a.action == "propose":
        if not a.step or len(a.step) != 1:
            raise ValueError("supply one --step")
        objectives.propose(a.id, a.step[0])
    elif a.action in ("approve", "reject"):
        if not a.step or len(a.step) != 1:
            raise ValueError("pass the exact proposed --step")
        objectives.decide_proposal(a.id, a.step[0], a.action == "approve")
    else:
        objectives.pause(a.id, a.action == "pause")


def cmd_runs(a):
    for r in ledger.list_runs(a.limit, a.project):
        print(f"{r['id']}  {r['project']:14} {r['status']:9} {r['pattern']:8} {r['winner'] or '-':14} {r['task']}")


def cmd_show(a):
    r = ledger.get_run(a.run_id)
    print(ledger.dumps(r) if r else f"no run {a.run_id}")


def cmd_diff(a):
    cfg = _cfg()
    r = ledger.get_run(a.run_id)
    if not r or not r["branch"]:
        sys.exit("that run has no branch")
    print(worktree.diff(cfg.projects[r["project"]], r["branch"]))


def cmd_accept(a):
    print(engine.accept(_cfg(), a.run_id, force=a.force))


def cmd_inbox(a):
    items = ledger.inbox()
    if not items:
        print("inbox empty")
    for r in items:
        flag = "BLOCKED" if r["status"] == "blocked" else "review "
        print(f"{flag} {r['id']}  {r['project']:14} {r['winner'] or '-':12} {r['task']}")
        if r["status"] == "blocked":
            print(f"        {r['summary'].splitlines()[0][:150]}")
    if items:
        print("\nfo diff <run> ; fo accept <run> [--force] ; fo discard <run>")


def cmd_audit(a):
    for rec in audit.tail(a.limit, a.run_id):
        extra = {k: v for k, v in rec.items() if k not in ("ts", "event")}
        print(f"{rec['ts']}  {rec['event']:14} {ledger.dumps(extra) if a.verbose else str(extra)[:160]}")


def cmd_policy(a):
    cfg = _cfg()
    if a.project not in cfg.projects:
        sys.exit(f"unknown project {a.project}")
    p = cfg.projects[a.project]
    if a.action == "reset":
        policy.reset_breaker(p)
        print("circuit breaker reset")
        return
    print(ledger.dumps({"safety": policy._merged(cfg, p, "safety", policy.DEFAULT_FLOORS),
                        "auto_merge": policy._merged(cfg, p, "auto_merge", policy.DEFAULT_AUTO),
                        "reviewer_rejections_in_a_row": policy.breaker_count(p)}))


def cmd_discard(a):
    engine.discard(_cfg(), a.run_id)
    print("discarded")


def cmd_status(a):
    a.no_probe = True
    cmd_doctor(a)
    cd = ledger.cooldowns()
    if cd:
        print("\ncooling down:")
        for c in cd:
            print(f"  {c['worker']}: {c['reason'][:120]}")
    print("\nrecent runs:")
    cmd_runs(argparse.Namespace(limit=5, project=None))


def cmd_serve(a):
    from .dashboard import serve
    serve(a.port, with_scheduler=not a.no_scheduler)


def cmd_schedule(a):
    from . import schedule
    if a.action == "list":
        items = schedule.load()
        for i in items:
            print(f"{i['id']}  {i['cron']:15} {i['project']:14} {'on ' if i.get('enabled', True) else 'off'} {i['task'][:70]}")
        if not items:
            print("no schedules: fo schedule add \"0 2 * * *\" \"task\" -p project")
    elif a.action == "add":
        if not (a.cron and a.task and a.project):
            sys.exit("usage: fo schedule add \"<cron>\" \"<task>\" -p <project>")
        i = schedule.add(a.cron, a.task, a.project, a.effort, a.pattern,
                         a.workers.split(",") if a.workers else None)
        print(f"added {i['id']}; runs while `fo serve` (or `fo scheduler`) is running")
    elif a.action == "remove":
        print("removed" if schedule.remove(a.cron) else "no such schedule")
    elif a.action == "run":
        out = schedule.run_one(next(i for i in schedule.load() if i["id"] == a.cron))
        print(f"run {out.run_id}: {out.status}")


def cmd_scheduler(a):
    from . import schedule
    s = schedule.Scheduler()
    print("scheduler running; Ctrl+C to stop")
    try:
        s.run()
    except KeyboardInterrupt:
        pass


def cmd_mcp(a):
    from .mcp_server import serve
    serve(a.transport)


def cmd_studio(a):
    from . import studio
    if a.action == "list":
        result = studio.listing()
    elif a.action == "create":
        result = studio.create(a.project, a.goal, a.criteria, a.file, a.editor, a.reviewer,
                               scout=a.scout, budget=a.budget, parallel=a.parallel, minutes=a.minutes,
                               memory=a.memory, quality_report=a.quality_report)
    elif a.action == "add":
        result = studio.add(a.board, a.task, a.file, after=a.after, contest=a.contest, test_author=a.test_author)
    elif a.action == "note":
        result = studio.note(a.board, a.kind, a.detail, item=a.item, target=a.target)
    elif a.action == "show":
        result = studio.report(a.board, a.events)
    else:
        if a.action == "retry":
            studio.retry(a.board, a.item)
        elif a.action == "pause":
            studio.pause(a.board)
        else:
            studio.start(a.board)
        result = studio.report(a.board)
    print(result if isinstance(result, str) else json.dumps(result, indent=2))


def studio_commands(sub):
    from . import studio
    group = sub.add_parser("studio", help="coordinate parallel work on a bounded, reviewed Git branch")
    group.set_defaults(fn=cmd_studio)
    actions = group.add_subparsers(dest="action", required=True)
    from . import continuity, swarm

    def command(name, handler, *fields):
        def invoke(a):
            options = ("file", "minutes", "include_files", "bare", "adaptive", "tester", "max_tokens", "parallel")
            kwargs = {k: v for k, v in vars(a).items() if k in fields or k in options}
            result = handler(**kwargs)
            print(json.dumps(result if result is not None else {"ok": True}, indent=2))

        parser = actions.add_parser(name)
        parser.set_defaults(fn=invoke)
        for field in fields:
            parser.add_argument(field, type=int if field == "slot" else str)
        return parser

    plan = command("prepare", swarm.prepare, "board", "worker")
    plan.add_argument("--file", help="CSV with board, revision, studio_item, subject, role and assignment")
    plan.add_argument("--minutes", type=int, default=60)
    plan.add_argument("--adaptive", action="store_true", help="release feedback waves with a blind tester")
    plan.add_argument("--tester", help="pooled local tester and challenger (default: separate calls on worker)")
    plan.add_argument("--max-tokens", type=int, help="stop new admissions at this reported total (default 32000)")
    plan.add_argument("--parallel", type=int, help="maximum adaptive proposal slots per wave (default 4)")
    command("launch", swarm.launch, "board")
    command("hold", swarm.pause, "board")
    command("close", swarm.close, "board")
    command("keep", swarm.select, "board", "slot")
    command("drop", lambda board, slot: swarm.select(board, slot, False), "board", "slot")
    command("link", continuity.link, "board", "aid", "label", "revision")
    command("compare", continuity.pair, "board", "before", "after", "protocol")
    command("judge", continuity.judge, "pid", "decision", "reason")
    command("lesson", continuity.lesson, "board", "job", "summary")
    command("checkpoint", continuity.checkpoint, "board", "next_step")
    command("export", continuity.export, "sid", "directory").add_argument("--include-files", action="store_true")
    command("restore", continuity.restore, "directory", "digest", "destination").add_argument("--bare", action="store_true")
    actions.add_parser("list")
    p = actions.add_parser("create", help="draft an owner-scoped board")
    p.add_argument("project")
    p.add_argument("goal")
    p.add_argument("--criteria", required=True)
    p.add_argument("--editor", action="append", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--scout", help="optional read-only worker for autonomous discovery")
    p.add_argument("--memory", action="append", default=[], help="published project note ID to include")
    p.add_argument("--quality-report", help="pin a reviewed report's limits and require test receipts")
    p.add_argument("--file", action="append", required=True)
    p.add_argument("--budget", type=int, default=8, help="maximum number of editor assignments")
    p.add_argument("--parallel", type=int, default=2)
    p.add_argument("--minutes", type=int, default=60)
    for name in ("start", "pause", "retry", "show", "add", "note"):
        p = actions.add_parser(name)
        p.add_argument("board")
        if name == "add":
            p.add_argument("task")
            p.add_argument("--file", required=True, action="append")
            p.add_argument("--after", action="append", default=[])
            p.add_argument("--test-author", help="reserve this approved editor for independent test items")
            p.add_argument("--contest", help="explicit alternatives, first passing candidate wins")
        elif name == "note":
            p.add_argument("kind", choices=studio.NOTES)
            p.add_argument("detail")
            p.add_argument("--target")
            p.add_argument("--item")
        elif name == "show":
            p.add_argument("--events", type=int, default=50)
        elif name == "retry":
            p.add_argument("item")


def main(argv=None):
    # Agent output can hold any Unicode; a legacy Windows console code page must not crash on it.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    p = argparse.ArgumentParser(prog="fo", description="FusionOpen: one harness for all your agents and models")
    from . import __version__
    p.add_argument("--version", action="version", version=f"FusionOpen {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create ~/.fusionopen with a starter config")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("doctor", help="check workers, sign-ins, keys and local endpoints")
    s.add_argument("--remote", action="store_true",
                   help="also probe remote providers used by enabled workers (spends a few tokens)")
    s.add_argument("--no-probe", action="store_true", help="skip endpoint probes")
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("probe", help="test an endpoint: models list, chat, tool calling")
    s.add_argument("provider", nargs="?", help="provider name from config.yaml (default: all)")
    s.add_argument("--model", "-m")
    s.set_defaults(fn=cmd_probe)
    sub.add_parser("status", help="workers, cooldowns, recent runs").set_defaults(fn=cmd_status)

    s = sub.add_parser("auth", help="sign in to a subscription CLI in its own profile")
    s.add_argument("worker")
    s.set_defaults(fn=cmd_auth)

    s = sub.add_parser("project", help="register the folders FusionOpen may work in")
    s.add_argument("action", choices=["add", "list", "remove"])
    s.add_argument("path", nargs="?")
    s.add_argument("--name")
    s.add_argument("--test", help="command that must pass, e.g. 'pytest -q'")
    s.add_argument("--workers", help="comma list of workers allowed in this project")
    s.add_argument("--effort", choices=["standard", "high", "max"])
    s.add_argument("--auto-merge", action="store_true",
                   help="let small diffs that pass tests merge without you (needs --test)")
    s.add_argument("--reviewer", help="api worker that must approve auto-merges")
    s.set_defaults(fn=cmd_project)

    s = sub.add_parser("run", help="run a task")
    s.add_argument("task")
    s.add_argument("--project", "-p")
    s.add_argument("--effort", "-e", choices=["standard", "high", "max"])
    s.add_argument("--pattern", choices=["single", "cascade", "critique", "fanout"])
    s.add_argument("--workers", "-w", help="comma list: skip planning and use these, in order")
    s.add_argument("--orchestrator", "-o", choices=["rules", "model"])
    s.add_argument("--dry-run", action="store_true", help="show the plan only")
    s.add_argument("--lane", choices=("interactive", "batch"), default="interactive")
    s.add_argument("--enqueue", action="store_true", help="save and return the task ID without waiting")
    s.add_argument("--key", help="stable request key for --enqueue")
    s.add_argument("--priority", type=int, default=0, help="priority for --enqueue (-10..10)")
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("evaluate", help="compare paired model results offline without switching models")
    s.add_argument("report", help="JSON file containing paired cases")
    s.add_argument("--min-cases", type=int, default=20)
    s.add_argument("--max-slowdown", type=float, default=1.25)
    s.set_defaults(fn=cmd_evaluate)

    s = sub.add_parser("coordinator", help="dispatch durable work without a dashboard")
    s.add_argument("--once", action="store_true", help="run at most one eligible task and exit")
    s.set_defaults(fn=cmd_coordinator)

    s = sub.add_parser("cluster", help="show scheduler capacity, signals and verified throughput")
    s.set_defaults(fn=cmd_cluster)
    commands = s.add_subparsers(dest="action")
    commands.add_parser("status", help="inspect local and paired capacity")
    c = commands.add_parser("set", help="configure a pool using coordinator-local hours")
    c.add_argument("name")
    for field in ("capacity", "day", "night"):
        c.add_argument("--" + field, type=int, required=True)
    c.add_argument("--interactive", type=int, default=1, help="slots protected from batch jobs")
    c.add_argument("--reserved", type=int, default=0, help="slots for external users")
    c.add_argument("--night-start", type=int, default=22)
    c.add_argument("--night-end", type=int, default=7)
    c.add_argument("--ttl", type=int, default=0, help="seconds before stale signals halt dispatch, 0 for manual")
    c = commands.add_parser("report", help="supply a temporary ceiling including active work")
    c.add_argument("name")
    c.add_argument("--available", type=int, required=True)
    c = commands.add_parser("sample", help="check a loopback model without generating tokens")
    c.add_argument("name")
    c.add_argument("--worker", required=True)
    c.add_argument("--metrics", action="store_true", help="also require vLLM running and waiting gauges")

    s = sub.add_parser("queue", help="inspect and control persistent assignments")
    s.add_argument("id", nargs="?")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--pause", action="store_true")
    g.add_argument("--resume", action="store_true")
    g.add_argument("--cancel", metavar="JOB")
    g.add_argument("--confirm-stopped", metavar="JOB", help="retire a silent worker after confirming its exit")
    s.set_defaults(fn=cmd_queue)

    s = sub.add_parser("objective", help="create a draft, approve work, or inspect progress")
    s.add_argument("action", choices=["list", "create", "start", "pause", "resume", "handoff",
                                      "propose", "approve", "reject", "correct", "decisions", "observe"],
                   help="observe reads a JSON measurement object on stdin and never queues an edit")
    s.add_argument("id", nargs="?")
    s.add_argument("--goal")
    s.add_argument("--project", "-p")
    s.add_argument("--criteria")
    s.add_argument("--step", action="append", help="one milestone, repeat in order")
    s.add_argument("--lead")
    s.add_argument("--partner")
    s.add_argument("--planner", help="API planner or, in director mode, an eligible read-only CLI")
    s.add_argument("--visual", action="store_true", help="director start only, request a test PNG for a loopback model")
    s.add_argument("--extra-steps", type=int, default=0, help="start only: authorize generated milestones inside batch budget")
    s.add_argument("--followup-file", action="append", metavar="PATH",
                   help="required for directors or --extra-steps, repeat for each permitted relative file")
    s.add_argument("--run-id", help="correct only: current review run")
    s.add_argument("--revision", help="correct only: full Git ID of the single child commit to verify")
    s.add_argument("--allow-file", action="append", metavar="PATH", help="correct only: exact file, repeat as needed")
    s.add_argument("--minutes", type=int, default=60, help="dispatch window for generated batches")
    s.add_argument("--reviewer")
    s.add_argument("--mode", choices=["supervised", "batch", "director"], default="supervised")
    s.add_argument("--budget", type=int, default=1)
    s.add_argument("--priority", type=int, default=0)
    s.add_argument("--key")
    s.set_defaults(fn=cmd_objective)

    s = sub.add_parser("runs", help="list recent runs")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--project")
    s.set_defaults(fn=cmd_runs)

    for name, fn, h in (("show", cmd_show, "run details"), ("diff", cmd_diff, "diff of a ready run"),
                        ("discard", cmd_discard, "delete a run's branch")):
        s = sub.add_parser(name, help=h)
        s.add_argument("run_id")
        s.set_defaults(fn=fn)

    s = sub.add_parser("accept", help="merge a ready run into the project")
    s.add_argument("run_id")
    s.add_argument("--force", action="store_true", help="merge even if a hard floor blocked it")
    s.set_defaults(fn=cmd_accept)

    sub.add_parser("inbox", help="runs waiting for your review").set_defaults(fn=cmd_inbox)

    s = sub.add_parser("audit", help="the audit trail")
    s.add_argument("run_id", nargs="?")
    s.add_argument("--limit", type=int, default=50)
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_audit)

    s = sub.add_parser("policy", help="show a project's safety policy or reset its breaker")
    s.add_argument("action", choices=["show", "reset"])
    s.add_argument("project")
    s.set_defaults(fn=cmd_policy)

    s = sub.add_parser("serve", help="web dashboard on http://127.0.0.1:8765, plus the scheduler")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-scheduler", action="store_true")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("schedule", help="recurring tasks: list | add <cron> <task> | remove <id> | run <id>")
    s.add_argument("action", choices=["list", "add", "remove", "run"])
    s.add_argument("cron", nargs="?", help="cron expression (add) or schedule id (remove/run)")
    s.add_argument("task", nargs="?")
    s.add_argument("--project", "-p")
    s.add_argument("--effort", "-e", choices=["standard", "high", "max"])
    s.add_argument("--pattern", choices=["single", "cascade", "critique", "fanout"])
    s.add_argument("--workers", "-w")
    s.set_defaults(fn=cmd_schedule)

    sub.add_parser("scheduler", help="run only the scheduler (no dashboard)").set_defaults(fn=cmd_scheduler)

    s = sub.add_parser("mcp", help="serve FusionOpen as an MCP server (for Hermes, Claude Code, Codex)")
    s.add_argument("--transport", default="stdio", choices=["stdio", "streamable-http"])
    s.set_defaults(fn=cmd_mcp)

    from . import runner
    runner.commands(sub)
    from . import qa_cli
    qa_cli.commands(sub)
    from . import gpu_agent
    gpu_agent.commands(sub)
    from . import hardware
    hardware.commands(sub)
    from . import registry
    registry.commands(sub)
    from . import onboarding
    onboarding.commands(sub)
    from . import companion, insights
    companion.commands(sub)
    insights.commands(sub)
    from . import inference_cli
    inference_cli.commands(sub)
    from . import readiness
    readiness.commands(sub)
    from . import traces
    traces.commands(sub)
    from . import learning, research
    learning.commands(sub)
    research.commands(sub)
    from . import desk
    desk.commands(sub)
    studio_commands(sub)
    features.commands(sub)
    evidence_commands(sub)
    from . import quality
    quality.commands(sub)
    a = p.parse_args(argv)
    try:
        a.fn(a)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
