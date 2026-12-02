"""Cost estimates from exact usage and a price table.

Session files keep usage exactly as the provider reports it, as integers per
billed category. Cost is derived from it when a report is made, from a price
table the user supplies (Flow ships none):

    {"version": "2026-12-01", "currency": "USD", "per_tokens": 1000000,
     "models": {"claude-x": {"input_tokens": 300, "output_tokens": 1500,
                             "cache_creation_input_tokens": 375,
                             "cache_read_input_tokens": 30}}}

Prices are integers in the currency's minor unit per ``per_tokens`` tokens; a
sub-cent price raises ``per_tokens`` so it stays an integer.

The cost of a set of calls sums ``tokens × price`` over every category of
every call and divides once, rounding once with ``halfEven``. A call with no
usage (no top-level token count), or a category the table has no price for,
makes the cost "unknown", never zero. A category reported as 0 tokens adds
nothing and needs no price. Every known cost is "estimated" and names the
table's version and SHA-256. A total outside signed 64 bits raises
``OverflowError``, as money does.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from .core import decode, div_round, encode


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class PriceTable:
    version: str
    currency: str
    per_tokens: int
    models: Mapping[str, Mapping[str, int]]
    sha256: str

    def __post_init__(self):
        # Read-only copies, so the prices always match the SHA-256 they cite.
        object.__setattr__(self, "models", MappingProxyType(
            {m: MappingProxyType(dict(p)) for m, p in self.models.items()}))

    @classmethod
    def load(cls, path: str | Path) -> "PriceTable":
        return cls.from_bytes(Path(path).read_bytes())

    @classmethod
    def from_bytes(cls, data: bytes) -> "PriceTable":
        raw = json.loads(data)
        if not isinstance(raw, dict):
            raise ValueError("price table: not a JSON object")
        version = raw.get("version")
        if not isinstance(version, str) or not version:
            raise ValueError("price table: version must be a non-empty string")
        currency = raw.get("currency")
        if not isinstance(currency, str) or decode(f"{currency}:0") is None:
            raise ValueError("price table: currency must be a code such as USD")
        per_tokens = raw.get("per_tokens")
        if not _is_int(per_tokens) or per_tokens <= 0:
            raise ValueError("price table: per_tokens must be a positive integer")
        models = raw.get("models")
        if not isinstance(models, dict):
            raise ValueError("price table: models must be an object")
        for model, prices in models.items():
            if not isinstance(prices, dict) or not all(
                    _is_int(p) and p >= 0 for p in prices.values()):
                raise ValueError(
                    f"price table: prices for {model} must be non-negative integers")
        return cls(version, currency, per_tokens, models, hashlib.sha256(data).hexdigest())


@dataclass(frozen=True)
class Cost:
    """``status`` is "estimated" (``minor`` set) or "unknown" (``reason`` set)."""

    status: str
    currency: str
    minor: int | None
    reason: str | None
    table_version: str
    table_sha256: str

    @property
    def wire(self) -> str | None:
        """The amount as ``CUR:minor``, or None when the cost is unknown."""
        return None if self.minor is None else encode(self.currency, self.minor)


def estimate_cost(calls: Iterable[tuple[str, Mapping | None]], table: PriceTable) -> Cost:
    """The cost of ``(model, usage)`` calls: summed exactly, divided and rounded once."""

    def unknown(reason: str) -> Cost:
        return Cost("unknown", table.currency, None, reason, table.version, table.sha256)

    total = 0
    for model, usage in calls:
        counts = {} if not isinstance(usage, Mapping) else {
            c: t for c, t in usage.items() if _is_int(t)}  # not a breakdown or a label
        if not counts:
            return unknown(f"no usage reported for a {model} call")
        prices = table.models.get(model, {})
        for category, tokens in counts.items():
            if tokens < 0:
                return unknown(f"negative {category} for a {model} call")
            if tokens == 0:
                continue
            if category not in prices:
                return unknown(f"no price for {category} on {model}")
            total += tokens * prices[category]
    minor = div_round(total, table.per_tokens, "halfEven")
    return Cost("estimated", table.currency, minor, None, table.version, table.sha256)
