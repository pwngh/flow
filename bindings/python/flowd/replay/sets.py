"""Three independent sets of replays, and what each session did in each.

Current A, current B and the candidate each replay every session three
times. A session here is a chain: one user message and its rounds (a
session file can hold several). Per session and set:

- ``stable``: all three replays matched;
- ``mixed``: some matched and some diverged;
- ``diverged``: all three diverged;
- ``stopped``: any replay stopped (a cap or an error). Reported apart; the
  session did not complete in that set.

Current A and B use the captured model and prompt; the candidate changes
the model or the one system prompt. A cap hit anywhere makes the whole
check inconclusive. Tools called: none, by construction.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from .loop import Outcome, Unreplayable, replay

SETS = ("current A", "current B", "candidate")


def classify(outcomes: list[Outcome]) -> str:
    statuses = {o.status for o in outcomes}
    if "stopped" in statuses:
        return "stopped"
    if statuses == {"matched"}:
        return "stable"
    if statuses == {"diverged"}:
        return "diverged"
    return "mixed"


@dataclass
class SessionResult:
    id: str
    by_set: dict[str, str] = field(default_factory=dict)  # set -> stable, mixed, diverged, stopped
    outcomes: dict[str, list[Outcome]] = field(default_factory=dict)


@dataclass
class Report:
    sessions: list[SessionResult]
    unreplayable: dict[str, str]  # id -> why the chain could not be replayed
    capped: bool  # a cap stopped a replay: the check is inconclusive
    model_calls: int
    tools_called: int = 0  # replay has no route to a tool

    def counts(self, name: str) -> Counter:
        return Counter(s.by_set[name] for s in self.sessions)


REPEATS = 3


def run_sets(chains: dict, client, *, model: str | None = None, system=None, budget=None) -> Report:
    """``chains`` maps an id to an eligible chain."""
    if (model is None) == (system is None):
        raise ValueError("the candidate changes the model or the system prompt: give exactly one")
    hook = budget.before_call if budget is not None else None
    results = {cid: SessionResult(cid) for cid in chains}
    unreplayable: dict[str, str] = {}
    capped = False
    calls = 0
    for name in SETS:
        change = {"model": model, "system": system} if name == "candidate" else {}
        for cid, chain in chains.items():
            if cid in unreplayable:
                continue
            runs = []
            for _ in range(REPEATS):
                try:
                    out = replay(chain, client, before_call=hook, **change)
                except Unreplayable as exc:
                    unreplayable[cid] = str(exc)
                    break
                calls += out.model_calls
                capped = capped or out.capped
                runs.append(out)
            if cid in unreplayable:
                continue
            results[cid].outcomes[name] = runs
            results[cid].by_set[name] = classify(runs)
    sessions = [r for cid, r in results.items() if cid not in unreplayable]
    return Report(sessions, unreplayable, capped, calls)
