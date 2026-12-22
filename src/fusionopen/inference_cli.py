"""Numeric what-if scenarios and owner-only configuration."""
from __future__ import annotations

from . import forecast, inference, inference_replay, ledger


def _run(args):
    options = {k: v for k, v in vars(args).items() if k in
               ("lane", "requests", "input_tokens", "output_tokens", "deadline", "model", "prefix_tokens") and v is not None}
    if args.op == "configure":
        data = inference.configure(args.project, args.policy, offers=[(n, float(i), float(o))
                                   for n, i, o in args.offer], budget=args.budget, share=args.share, **options)
    elif args.op == "clear":
        data = inference.clear(args.project)
    elif args.op == "plan":
        data = inference.plan(args.project, policy=args.policy, **options)
    elif args.op == "simulate":
        data = forecast.simulate(forecast.workload(**options), args.policy, inference.money(args.budget))
    elif args.op == "import":
        data = inference.save_replay(args.project, args.worker, args.path, args.slots, follow=args.follow)
    else:
        data = inference_replay.replay(args.path, args.slots)
    print(ledger.dumps(data))


def commands(sub):
    parser = sub.add_parser("inference", help="preview capacity and routing without contacting any model")
    actions = parser.add_subparsers(dest="op", required=True)
    for op, help_text in (("plan", "preview a project and explain the recommendation"),
                          ("configure", "save advisory policy and optional usage sharing"),
                          ("simulate", "compare synthetic providers offline"),
                          ("replay", "evaluate a Swarm JSON export offline"),
                          ("import", "save one sanitized replay summary for a project"),
                          ("clear", "remove advisory settings and shared replay")):
        cmd = actions.add_parser(op, help=help_text)
        cmd.set_defaults(fn=_run)
        if op not in ("simulate", "replay"):
            cmd.add_argument("project")
        if op == "import":
            cmd.add_argument("worker")
            cmd.add_argument("--follow", action="store_true", help="refresh on completed, append-only waves")
        if op in ("import", "replay"):
            cmd.add_argument("path")
            cmd.add_argument("--slots", type=int, default=128)
        if op in ("plan", "configure", "simulate"):
            cmd.add_argument("--policy", choices=forecast.POLICIES, default=None if op == "plan" else "local-only")
            cmd.add_argument("--lane", choices=["interactive", "batch"])
            cmd.add_argument("--model")
            for flag in ("requests", "input-tokens", "output-tokens", "deadline", "prefix-tokens"):
                cmd.add_argument("--" + flag, type=int)
        if op == "configure":
            cmd.add_argument("--share", action="store_true", help="include the plan in Companion usage reports")
            cmd.add_argument("--offer", nargs=3, action="append", default=[],
                             metavar=("WORKER", "USD_IN_PER_M", "USD_OUT_PER_M"))
        if op in ("configure", "simulate"):
            cmd.add_argument("--budget", type=float, default=1 if op == "simulate" else 0,
                             help="maximum estimated API dollars for the full scenario")
