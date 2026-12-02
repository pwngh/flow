"""The verdict of a release check.

From three independent sets of replays (``flowd.replay.sets``):

- The cohort is the sessions completed (no stopped replay) in all three sets.
- A regression is a session stable in current A and mixed or diverged in the
  other set. Regressions from A to the candidate are the score; regressions
  from A to B, the same definition, are the allowance.
- Passed at or below the allowance; failed above both the allowance plus 3
  and 1.5 times the allowance; inconclusive in between. The margins are
  settings, a rule of thumb, not a statistical test.
- Fewer than 90% of eligible sessions completed in all three sets, or any
  cap stop: inconclusive. Never passed in either case.

Every tool-call change counts, whatever its label. The verdict holds counts
and reason codes only, never a payload.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

STATUSES = ("stable", "mixed", "diverged", "stopped")
SETS = ("current A", "current B", "candidate")


COVERAGE = 0.9  # the share of eligible sessions that must complete; not a setting


@dataclass(frozen=True)
class Margins:
    extra: int = 3  # fail only above the allowance plus this...
    factor: float = 1.5  # ...and above this many times the allowance


@dataclass(frozen=True)
class Verdict:
    verdict: str  # passed, failed, inconclusive
    reason: str  # a reason code
    eligible: int
    replayed: int  # eligible sessions replayed; the rest could not be
    cohort: int
    score: int  # regressions, current A to candidate
    allowance: int  # regressions, current A to current B
    threshold: float  # the score must exceed this to fail
    counts: dict  # set -> status -> sessions
    capped: bool
    tools_called: int
    extra: int  # the margins this verdict was decided with
    factor: float

    def to_dict(self) -> dict:
        return asdict(self)


def _regression(a: str, other: str) -> bool:
    return a == "stable" and other in ("mixed", "diverged")


def decide(by_session: dict[str, dict[str, str]], *, eligible: int, capped: bool, tools_called: int = 0,
           margins: Margins = Margins()) -> Verdict:
    """``by_session`` maps a session id to {set: status} for every session
    that was replayed; ``eligible`` counts every eligible session, replayed
    or not."""
    counts = {s: {st: 0 for st in STATUSES} for s in SETS}
    for by_set in by_session.values():
        for s in SETS:
            counts[s][by_set.get(s, "stopped")] += 1
    cohort = [b for b in by_session.values() if all(b.get(s, "stopped") != "stopped" for s in SETS)]
    score = sum(_regression(b["current A"], b["candidate"]) for b in cohort)
    allowance = sum(_regression(b["current A"], b["current B"]) for b in cohort)
    threshold = max(allowance + margins.extra, margins.factor * allowance)

    def result(verdict: str, reason: str) -> Verdict:
        return Verdict(verdict, reason, eligible, len(by_session), len(cohort), score, allowance, threshold,
                       counts, capped, tools_called, margins.extra, margins.factor)

    if eligible == 0:
        return result("inconclusive", "no_eligible_sessions")
    if capped:
        return result("inconclusive", "cap_stop")
    if len(cohort) < math.ceil(COVERAGE * eligible):
        return result("inconclusive", "coverage_below_threshold")
    if tools_called:  # cannot happen (replay has no route to a tool); never a pass
        return result("failed", "tool_called_during_replay")
    if score <= allowance:
        return result("passed", "within_allowance")
    if score > threshold:
        return result("failed", "regressions_above_threshold")
    return result("inconclusive", "regressions_between_allowance_and_threshold")
