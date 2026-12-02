"""Compare a replay's calls with the recording's, apart from fixture lookup.

A replay matched only if it asked for the same calls, with the same
arguments, in the same order, and no more or fewer. Finding a fixture for
every call is not enough: a skipped call or two calls in another order is a
divergence too.
"""

from __future__ import annotations


def first_difference(recorded: list, replayed: list) -> int | None:
    """The index of the first call that differs, or None if the sequences
    are the same."""
    for i, (a, b) in enumerate(zip(recorded, replayed)):
        if a.key != b.key:
            return i
    if len(recorded) != len(replayed):
        return min(len(recorded), len(replayed))
    return None
