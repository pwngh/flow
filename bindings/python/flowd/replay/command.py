"""``flow replay``: replay recorded sessions on a candidate, three sets.

    flow replay <session files or folders>... (--model M | --system-prompt FILE) --caps FILE [--json]

Reads the session files (FLOW_HOME's key checks each seal), replays every
eligible chain three times in each of three sets (current A, current B, the
candidate) on fixtures only, and prints the counts per set. It calls the
model API (the ``replay`` extra and ANTHROPIC_API_KEY); it never calls a tool.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ..session import UnsupportedSession, read_session
from ..session.chains import derive
from ..session.home import flow_home, read_key
from .caps import Budget, Caps
from .sets import SETS, run_sets


def load_chains(paths: list[str], key: bytes) -> tuple[dict, dict]:
    """Eligible chains by id, and the ids left out with the reason."""
    files = []
    for p in map(Path, paths):
        files += sorted(p.rglob("*.jsonl")) if p.is_dir() else [p]
    chains, left_out = {}, {}
    for f in files:
        try:
            session = read_session(f, key)
        except (UnsupportedSession, OSError) as exc:
            left_out[str(f)] = f"unreadable: {exc}"
            continue
        for c in derive(session).chains:
            cid = f"{f}#{c.first_n}"
            if c.eligible:
                chains[cid] = c
            else:
                left_out[cid] = f"{c.status}: {'; '.join(c.reasons)}"
    return chains, left_out


def report_json(report, left_out: dict) -> dict:
    return {
        "inconclusive": report.capped,
        "sets": {name: dict(report.counts(name)) for name in SETS},
        "sessions": {s.id: s.by_set for s in report.sessions},
        "unreplayable": report.unreplayable,
        "left_out": left_out,
        "capped": report.capped,
        "model_calls": report.model_calls,
        "tools_called": report.tools_called,
        "input_token_cap": "estimated before each call, not a hard limit",
    }


def report_text(report, left_out: dict) -> str:
    lines = [f"Replayed {len(report.sessions)} session(s); {len(left_out)} chain(s) left out as not eligible, "
             f"{len(report.unreplayable)} not replayable.", "",
             "                    " + "".join(f"{n:>12}" for n in SETS)]
    for status in ("stable", "mixed", "diverged", "stopped"):
        lines.append(f"  {status:<18}" + "".join(f"{report.counts(n)[status]:>12}" for n in SETS))
    lines += ["", f"Model calls: {report.model_calls}. Tools called during replay: {report.tools_called}.",
              "The input-token cap is an estimate taken before each call, not a hard limit."]
    if report.capped:
        lines.append("A cap stopped a replay: this check is inconclusive.")
    return "\n".join(lines)


def main(args, client_factory=None) -> int:
    try:
        caps = Caps.from_file(args.caps)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"flow replay: the caps file is not usable ({exc})", file=sys.stderr)
        return 2
    try:
        system = Path(args.system_prompt).read_text(encoding="utf-8") if args.system_prompt is not None else None
    except (OSError, UnicodeError) as exc:
        print(f"flow replay: the system prompt file is not readable UTF-8 text ({exc})", file=sys.stderr)
        return 2
    try:
        key = read_key(flow_home())
    except (OSError, ValueError):
        print("flow replay: no Flow key to check the session files with", file=sys.stderr)
        return 2
    chains, left_out = load_chains(args.sessions, key)
    if client_factory is None:
        from .model import AnthropicModel as client_factory  # noqa: N813
    client = client_factory()
    report = run_sets(chains, client, model=args.model, system=system, budget=Budget(caps, client))
    print(json.dumps(report_json(report, left_out), indent=2) if args.json else report_text(report, left_out))
    return 0
