#!/usr/bin/env python3
"""Check what milestone 1 captured: seals, chains, links, and planted values.

    python scripts/check_capture.py [--home DIR] [--since YYYY-MM-DD] [--show] [--find TEXT ...]

Reads every session file under ``$FLOW_HOME/sessions`` (``--home``, default
``$FLOW_HOME`` or ``~/.flow``) and prints, per file, whether its seal holds
and each chain's status and reason; then the share of chains that pass the
chain rule (eligible, of all chains in sealed files), and the tool calls
whose results were linked by id. With ``--find``, it also searches every
byte of every file under the home (logs included) for each value, which is
how a planted value is shown to be redacted; that only counts once the run
shows the planted prompt was captured in a sealed file. Exits 1 if a value
was found or a file is not sealed.

Run it with the Python that has ``pwngh-flow`` installed. It only reads.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--home", default=os.environ.get("FLOW_HOME") or str(Path.home() / ".flow"))
    parser.add_argument("--since", help="only session folders on or after this date (YYYY-MM-DD)")
    parser.add_argument("--find", action="append", default=[], help="a value that must appear in no file")
    parser.add_argument("--show", action="store_true",
                        help="print each chain's user message (as stored, redacted) and its tool calls")
    parser.add_argument("--marker", default="M1RUNMARKER",
                        help="with --show, print the user message from this word on (default M1RUNMARKER)")
    args = parser.parse_args()

    from flowd.session import UnsupportedSession, read_session
    from flowd.session.chains import derive
    from flowd.session.home import read_key

    home = Path(args.home)
    key = read_key(home)
    files = sorted((home / "sessions").rglob("*.jsonl")) if (home / "sessions").is_dir() else []
    if args.since:
        since = args.since.replace("-", "/")
        files = [f for f in files if "/".join(f.relative_to(home / "sessions").parts[:3]) >= since]

    unsealed = 0
    statuses: Counter = Counter()
    reasons: Counter = Counter()
    linked = calls = sealed_chains = 0
    for path in files:
        try:
            session = read_session(path, key)
        except UnsupportedSession as exc:
            print(f"{path.name}: unreadable ({exc})")
            unsealed += 1
            continue
        unsealed += session.status != "sealed"
        derived = derive(session)
        print(f"{path.relative_to(home)}: {session.status}"
              + (f" ({'; '.join(session.reasons)})" if session.reasons else "")
              + f", {len(session.events)} events, {len(derived.chains)} chains, {len(derived.side)} side requests")
        for c in derived.chains:
            answered = sum(t.answered for t in c.tool_calls)
            print(f"  chain at event {c.first_n}: {c.status}"
                  + (f" ({'; '.join(c.reasons)})" if c.reasons else "")
                  + f", {len(c.rounds)} rounds, {answered} of {len(c.tool_calls)} tool calls linked")
            if args.show:
                first = (c.rounds[0].body.get("messages") or [{}])[0] if c.rounds else {}
                content = first.get("content") if isinstance(first, dict) else None
                if isinstance(content, list):
                    content = " ".join(b.get("text", "") for b in content if isinstance(b, dict))
                content = str(content)
                at = content.find(args.marker)  # past any reminder text the agent put first
                print(f"    user message: {content[max(at, 0):][:300]}")
                for t in c.tool_calls:
                    print(f"    tool call {t.name} id {t.id}: {'result linked' if t.answered else 'no result'}")
            if session.status == "sealed":
                sealed_chains += 1
                statuses[c.status] += 1
                for r in c.reasons:
                    reasons[r] += 1
            if session.status == "sealed":
                linked += answered
                calls += len(c.tool_calls)

    print()
    print(f"Session files: {len(files)}")
    if unsealed:
        print(f"RUN INCOMPLETE: {unsealed} file(s) are not sealed or not readable; "
              "the numbers below count sealed files only")
    if sealed_chains:
        share = statuses["eligible"] / sealed_chains
        print(f"Chains in sealed files: {sealed_chains}; eligible {statuses['eligible']} ({share:.0%})")
        for status, n in sorted(statuses.items()):
            print(f"  {status}: {n}")
        for reason, n in reasons.most_common():
            print(f"  reason: {reason} ({n})")
    print(f"Tool calls linked to their results by id, in sealed files: {linked} of {calls}")

    found = False
    for value in args.find:
        needle = value.encode()
        hits = [p for p in home.rglob("*") if p.is_file() and not p.is_symlink() and needle in p.read_bytes()]
        for p in hits:
            print(f"FOUND the value in {p}")
        found = found or bool(hits)
        if not hits:
            print(f"Not found in any file under {home}: {len(value)}-character value")
    return 1 if found or unsealed else 0


if __name__ == "__main__":
    sys.exit(main())
