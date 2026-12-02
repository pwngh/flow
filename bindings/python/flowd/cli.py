"""The ``flow`` command.

``flow`` records and checks AI agent sessions. The C runtime's command is
``flowd``; this one never shares its name.
"""

from __future__ import annotations

import argparse
import sys

from . import __version__

def _agent(args: argparse.Namespace) -> int:
    from .agents import claude, claude_mcp

    if args.mcp and args.action != "on":
        print("flow agent: --mcp goes with on; off restores the MCP servers too", file=sys.stderr)
        return 2
    try:
        if args.action == "on":
            out = claude.on()
            if args.mcp:
                out += "\n" + claude_mcp.on()
        elif args.action == "off":
            # The MCP entries first: an edited one stops everything, unchanged.
            out = "\n".join(filter(None, (claude_mcp.off(), claude.off())))
        else:
            out = claude.status()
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


def _index(args: argparse.Namespace) -> int:
    import os

    from .session import index
    from .session.home import flow_home

    from .session.home import PrivacyError, key_path

    os.umask(0o077)
    home = flow_home()
    if not key_path(home).exists():
        print("flow index: nothing has been recorded yet", file=sys.stderr)
        return 2
    try:
        n = index.rebuild(home)
    except PrivacyError as exc:
        print(f"flow index: {exc}", file=sys.stderr)
        return 2
    print(f"indexed {n} session file{'' if n == 1 else 's'}")
    return 0


def _sessions(args: argparse.Namespace) -> int:
    import os
    from datetime import datetime, timezone

    from .session import index
    from .session.home import flow_home

    from .session.home import PrivacyError, key_path

    os.umask(0o077)
    home = flow_home()
    if not key_path(home).exists():
        print("flow sessions: nothing has been recorded yet", file=sys.stderr)
        return 2
    try:
        index.refresh(home)
    except PrivacyError as exc:
        print(f"flow sessions: {exc}", file=sys.stderr)
        return 2
    since = None
    if args.since:
        try:
            since = int(datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
        except ValueError:
            print("flow sessions: --since takes a date, YYYY-MM-DD", file=sys.stderr)
            return 2
    rows = index.sessions(home, status=args.status, user=args.user, since_ms=since, limit=args.limit)
    if args.json:
        print(index.to_json(rows))
        return 0
    if not rows:
        print("no sessions")
    for r in rows:
        started = (datetime.fromtimestamp(r["started_ms"] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")
                   if r["started_ms"] else "?")
        line = f"{started}  {r['status']:<10}  {r['eligible_chains']}/{r['chains']} chains eligible  {r['file']}"
        if r["reason"]:
            line += f"  ({r['reason']})"
        print(line)
    return 0


def _view(args: argparse.Namespace) -> int:
    from .viewer.server import run

    return run(args.port, args.prices)


def _replay(args: argparse.Namespace) -> int:
    from .replay.command import main as replay_main

    return replay_main(args)


def _check(args: argparse.Namespace) -> int:
    from .check.command import main as check_main

    return check_main(args)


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
    agent.add_argument("--mcp", action="store_true",
                       help="with on: also start this folder's stdio MCP servers behind Flow's proxy")
    agent.set_defaults(func=_agent)

    summary = "Rebuild the session index from the session files."
    idx = commands.add_parser("index", help=summary, description=summary)
    idx_commands = idx.add_subparsers(dest="action", metavar="<action>", required=True)
    idx_commands.add_parser("rebuild", help=summary).set_defaults(func=_index)

    summary = "List recorded sessions, newest first."
    ses = commands.add_parser("sessions", help=summary, description=summary)
    ses.add_argument("--status", choices=("sealed", "incomplete", "invalid", "unreadable"))
    ses.add_argument("--user", help="the user the agent reported (advisory)")
    ses.add_argument("--since", help="sessions started on or after this date (YYYY-MM-DD)")
    ses.add_argument("--limit", type=int, default=50)
    ses.add_argument("--json", action="store_true", help="print JSON")
    ses.set_defaults(func=_sessions)

    summary = "Show recorded sessions in the browser, on this machine only."
    view = commands.add_parser("view", help=summary, description=summary)
    view.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: a free one)")
    view.add_argument("--prices", metavar="FILE",
                      help="price table for cost estimates (default: $FLOW_HOME/prices.json if present)")
    view.set_defaults(func=_view)

    summary = "Replay recorded sessions on a candidate model or prompt, on recorded tool results only."
    rep = commands.add_parser("replay", help=summary, description=summary)
    rep.add_argument("sessions", nargs="+", help="session files, or folders of them")
    which = rep.add_mutually_exclusive_group(required=True)
    which.add_argument("--model", help="the candidate model")
    which.add_argument("--system-prompt", help="a file holding the candidate system prompt")
    rep.add_argument("--caps", required=True, help="a JSON file: model_calls, max_tokens, input_tokens")
    rep.add_argument("--json", action="store_true", help="print JSON")
    rep.set_defaults(func=_replay)

    summary = "The release check: replay, decide passed, failed or inconclusive, and report."
    chk = commands.add_parser("check", help=summary, description=summary)
    chk.add_argument("sessions", nargs="+", help="session files, or folders of them")
    which = chk.add_mutually_exclusive_group(required=True)
    which.add_argument("--model", help="the candidate model")
    which.add_argument("--system-prompt", help="a file holding the candidate system prompt")
    chk.add_argument("--caps", required=True, help="a JSON file: model_calls, max_tokens, input_tokens")
    chk.add_argument("--sha", required=True, help="the commit the check is for")
    chk.add_argument("--json", help="write the JSON report here")
    chk.add_argument("--markdown", help="write the Markdown report here")
    chk.set_defaults(func=_check)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    return args.func(args)
