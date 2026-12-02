"""The ``flow`` command.

``flow`` records and checks AI agent sessions. The C runtime's command is
``flowd``; this one never shares its name.
"""

from __future__ import annotations

import argparse
import sys

from . import __version__

def _agent(args: argparse.Namespace) -> int:
    from .agents import claude

    try:
        out = {"on": claude.on, "off": claude.off, "status": claude.status}[args.action]()
    except claude.AgentError as exc:
        print(f"flow agent {args.action}: {exc}", file=sys.stderr)
        return 1
    print(out)
    return 0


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


def _retention(args: argparse.Namespace) -> int:
    from .session import retention
    from .session.home import PrivacyError, flow_home, load_config

    home = flow_home()
    try:
        days = load_config(home)["retention_days"]
        removed = retention.apply(home, days)
    except (PrivacyError, ValueError) as exc:
        print(f"flow retention: {exc}", file=sys.stderr)
        return 2
    print(f"removed {removed} session file{'' if removed == 1 else 's'} older than {days} days")
    return 0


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

    summary = "Delete session files older than the retention limit."
    ret = commands.add_parser("retention", help=summary, description=summary)
    ret_commands = ret.add_subparsers(dest="action", metavar="<action>", required=True)
    apply = ret_commands.add_parser("apply", help="delete expired session files now "
                                                  "(retention_days in config.json, default 30)")
    apply.set_defaults(func=_retention)

    summary = "Turn recording on or off for an agent, or show its state."
    agent = commands.add_parser("agent", help=summary, description=summary)
    agent.add_argument("action", choices=("on", "off", "status"))
    agent.add_argument("agent", choices=("claude",), help="the agent (only claude for now)")
    agent.set_defaults(func=_agent)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    return args.func(args)
