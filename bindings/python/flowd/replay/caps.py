"""Caps on what a check may spend, enforced before every model call.

- model calls per check, every attempt counted (a retry is a call);
- ``max_tokens`` per call: a chain whose captured limit is above the cap is
  not sent;
- input tokens per call, estimated before sending on the fully assembled
  request (the candidate's prompt, the history, the recorded results
  appended) with the provider's token-counting endpoint. That count is an
  estimate, so this is an estimated preflight limit, not a hard one.

A cap hit, or a count that can't be had, stops the replay; the check that
holds it is then inconclusive, never passed. No session is quietly dropped.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Caps:
    model_calls: int
    max_tokens: int
    input_tokens: int

    @classmethod
    def from_file(cls, path) -> "Caps":
        data = json.loads(Path(path).read_text())
        caps = cls(**{k: data[k] for k in ("model_calls", "max_tokens", "input_tokens")})
        for k, v in vars(caps).items():
            if not isinstance(v, int) or isinstance(v, bool) or v < 1:
                raise ValueError(f"{k} must be a whole number above 0")
        return caps


class Budget:
    """One check's spending. ``before_call`` is the replay loop's hook."""

    def __init__(self, caps: Caps, client):
        self.caps = caps
        self.client = client
        self.calls = 0

    def before_call(self, request: dict) -> str | None:
        if self.calls >= self.caps.model_calls:
            return f"cap: {self.caps.model_calls} model calls per check reached"
        limit = request.get("max_tokens")
        if not _whole(limit) or limit < 1:
            return f"cap: max_tokens {limit!r} is not a whole number above 0"
        if limit > self.caps.max_tokens:
            return f"cap: max_tokens {limit} is above {self.caps.max_tokens}"
        try:
            estimate = self.client.count_tokens(request)
        except Exception as exc:  # no count, no call: the check is inconclusive
            return f"cap: the input token count is unavailable ({type(exc).__name__})"
        if not _whole(estimate) or estimate < 0:
            return f"cap: the input token count is unusable ({estimate!r})"
        if estimate > self.caps.input_tokens:
            return f"cap: an estimated {estimate} input tokens is above {self.caps.input_tokens}"
        self.calls += 1  # the call is made right after this returns
        return None


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
