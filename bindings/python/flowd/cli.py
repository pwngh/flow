"""The ``flow`` command.

``flow`` records and checks AI agent sessions. The C runtime's command is
``flowd``; this one never shares its name.
"""

from __future__ import annotations

import argparse
import sys

from . import __version__

# Commands that later slices fill in. Each prints a plain message and exits 2
# until then.
_PLANNED = {
    "agent": "Turn recording on or off for an agent (on, off, status).",
    "retention": "Delete session files older than the retention limit.",
}


def _not_available(args: argparse.Namespace) -> int:
    print(f"flow {args.command}: not available in this version", file=sys.stderr)
    return 2


def _gateway(args: argparse.Namespace) -> int:
    try:
        import uvicorn  # noqa: F401

        from .gateway.server import run
    except ImportError:
        print("flow gateway needs the gateway extra: pip install 'pwngh-flow[gateway]'", file=sys.stderr)
        return 2
    return run(args.port, args.upstream)


def _recorder(args: argparse.Namespace) -> int:
    from .session.recorder import run

    return run()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flow",
        description="Record what an AI agent did and check model or prompt changes against it.",
    )
    parser.add_argument("--version", action="version", version=f"flow {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="<command>")

    summary = "Forward model API calls and copy them to the recorder."
    gateway = commands.add_parser("gateway", help=summary, description=summary)
    gateway.add_argument("--port", type=int, default=47820, help="port on 127.0.0.1 (default 47820)")
    gateway.add_argument("--upstream", default="https://api.anthropic.com",
                         help="where calls go (default https://api.anthropic.com)")
    gateway.set_defaults(func=_gateway)

    summary = "Write the gateway's copies to session files."
    commands.add_parser("recorder", help=summary, description=summary).set_defaults(func=_recorder)

    for name, summary in _PLANNED.items():
        sub = commands.add_parser(name, help=summary, description=summary)
        sub.set_defaults(func=_not_available)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    return args.func(args)
