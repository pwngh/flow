"""The recorded calls of one chain, served by occurrence.

The k-th time a replay asks for a tool with the same name and the same
arguments (compared as RFC 8785 canonical JSON), it gets the k-th recorded
result of that exact call. Exact match only.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..session import jcs


@dataclass(frozen=True)
class Call:
    name: str
    input: object

    @property
    def key(self) -> tuple[str, bytes]:
        return self.name, jcs.canonical(self.input)


@dataclass(frozen=True)
class Fixture:
    call: Call
    content: object  # the tool_result content as recorded
    is_error: bool


class FixtureBook:
    def __init__(self, fixtures: list[Fixture]):
        self.recorded = [f.call for f in fixtures]
        self._by_key: dict[tuple, list[Fixture]] = {}
        for f in fixtures:
            self._by_key.setdefault(f.call.key, []).append(f)

    @classmethod
    def from_chain(cls, chain) -> "FixtureBook":
        """The answered tool calls of a derived chain, in the order recorded."""
        return cls([Fixture(Call(t.name, t.input), t.result, bool(t.is_error))
                    for t in chain.tool_calls if t.answered])

    def get(self, call: Call, k: int) -> Fixture | None:
        """The k-th (from 0) recorded result of exactly this call, if any."""
        matches = self._by_key.get(call.key, [])
        return matches[k] if k < len(matches) else None
