"""Owner-only workstation configuration, captures and visual comparisons."""
import json

from . import desktops, studio, visual


def run(args):
    fields = {k: v for k, v in vars(args).items() if k in args.parameters}
    print(json.dumps(args.operation(**fields), indent=2, default=str))


def commands(sub):
    desk = sub.add_parser("desktop", help="manage private NOCA workstations").add_subparsers(required=True)
    qa = sub.add_parser("qa", help="sample, inspect and review matched replay frames").add_subparsers(required=True)

    def command(group, name, fn, help_text, positional="", **optional):
        parser = group.add_parser(name, help=help_text)
        for key in positional.split():
            parser.add_argument(key)
        for key, options in optional.items():
            parser.add_argument("--" + key.replace("_", "-"), **options)
        parser.set_defaults(fn=run, operation=fn, parameters=[*positional.split(), *optional])

    required = dict(required=True)
    command(desk, "register", desktops.register, "authorize a private HTTPS controller", "name project",
            url=required, ca=required, token_file=required, button=dict(type=int, nargs=2, metavar="PX"),
            reference=dict(help="owner-approved PNG showing the replay button"))
    command(desk, "list", desktops.listing, "show grants and reservations without credentials")
    command(desk, "manage", desktops.manage, "enable, disable or forget an idle desktop", "name action")
    command(desk, "reserve", desktops.reserve, "reserve a workstation for one board", "name board",
            minutes=dict(type=int, default=10))
    command(desk, "release", desktops.release, "release a lease", "name lease",
            recovered=dict(action="store_true", help="confirm an expired, interrupted capture has stopped"))
    protocol = dict(replay=required, camera=required, cues=dict(nargs="+", type=int, required=True, metavar="MS"))
    command(qa, "capture", desktops.capture, "sample a reserved NOCA desktop", "board name lease revision",
            trigger=dict(action="store_true", help="click the pinned replay button once before sampling"), **protocol)
    command(qa, "sample", visual.sample_file, "sample a linked PNG or MP4", "board aid",
            start_ms=dict(type=int, default=0, help="MP4 clip origin in milliseconds"), **protocol)
    command(qa, "compare", visual.compare, "measure matching takes and create review pairs",
            "board baseline candidate question", limit=dict(type=float, default=10),
            region=dict(type=int, nargs=4, metavar="PX"))
    command(qa, "review", visual.review, "queue one advisory local vision review", "board pair worker")
    command(qa, "show", lambda board: studio.report(board)["visual"], "list captures, metrics and advice", "board")
    command(qa, "export", visual.export, "export published owner preferences privately", "board directory")
