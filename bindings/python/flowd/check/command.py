"""``flow check``: replay, decide, report.

    flow check <sessions>... (--model M | --system-prompt FILE) --caps FILE --sha SHA
               [--json PATH] [--markdown PATH]

Runs ``flow replay``'s three sets, decides the verdict, prints the Markdown
report, and writes the JSON and Markdown reports where asked. Exits 0 only
when the verdict is passed; failed and inconclusive both exit 1.
"""

from __future__ import annotations

import sys
from pathlib import Path

from ..replay.caps import Budget, Caps
from ..replay.command import load_chains
from ..replay.sets import run_sets
from ..session.home import flow_home, read_key
from .report import render_json, render_markdown
from .verdict import decide

def main(args, client_factory=None) -> int:
    try:
        caps = Caps.from_file(args.caps)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"flow check: the caps file is not usable ({exc})", file=sys.stderr)
        return 2
    try:
        system = Path(args.system_prompt).read_text(encoding="utf-8") if args.system_prompt is not None else None
    except (OSError, UnicodeError) as exc:
        print(f"flow check: the system prompt file is not readable UTF-8 text ({exc})", file=sys.stderr)
        return 2
    try:
        key = read_key(flow_home())
    except (OSError, ValueError):
        print("flow check: no Flow key to check the session files with", file=sys.stderr)
        return 2
    chains, _left_out = load_chains(args.sessions, key)
    if client_factory is None:
        from ..replay.model import AnthropicModel as client_factory  # noqa: N813
    client = client_factory()
    report = run_sets(chains, client, model=args.model, system=system, budget=Budget(caps, client))
    by_session = {s.id: s.by_set for s in report.sessions}
    verdict = decide(by_session, eligible=len(chains), capped=report.capped, tools_called=report.tools_called)
    try:
        markdown = render_markdown(verdict, sha=args.sha, model=args.model)
        data = render_json(verdict, sha=args.sha, model=args.model)
    except ValueError as exc:
        print(f"flow check: {exc}", file=sys.stderr)
        return 2
    if args.json:
        Path(args.json).write_text(data)
    if args.markdown:
        Path(args.markdown).write_text(markdown)
    print(markdown)
    return 0 if verdict.verdict == "passed" else 1
