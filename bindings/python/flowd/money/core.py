"""A Python carrier of @pwngh/money 0.3.0 (commit 5c7d680).

Implements the vector families ``exp``, ``div``, ``muldiv``, ``enc`` and
``dec``, and passes every vector in them
(``conformance/money/money.vectors.json``). An amount is a currency and an
integer count of its minor units within signed 64 bits. Python integers are
unbounded, so intermediates never overflow; results outside 64 bits raise
``OverflowError``, as money's ``RangeError``.
"""

from __future__ import annotations

import re

I64_MIN = -(2**63)
I64_MAX = 2**63 - 1
ROUNDING = ("floor", "ceil", "trunc", "halfEven", "halfUp")

_EXPONENTS = {
    **dict.fromkeys(("BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG",
                     "RWF", "UGX", "UYI", "VND", "VUV", "XAF", "XOF", "XPF"), 0),
    **dict.fromkeys(("BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"), 3),
    **dict.fromkeys(("CLF", "UYW"), 4),
}
_CURRENCY = re.compile(r"[A-Z]{3,12}")
_WIRE = re.compile(r"([A-Z]{3,12}):(0|-?[1-9][0-9]*)")


def exponent(currency: str) -> int:
    """ISO 4217 minor-unit exponent; 2 for any other code."""
    return _EXPONENTS.get(currency, 2)


def _check_i64(minor: int) -> int:
    if minor < I64_MIN or minor > I64_MAX:
        raise OverflowError("i64 overflow")
    return minor


def div_round(num: int, den: int, mode: str) -> int:
    """``num / den`` rounded once by ``mode``; the result must fit in 64 bits."""
    if den == 0:
        raise ZeroDivisionError("div_round: zero divisor")
    if mode not in ROUNDING:
        raise ValueError(f"div_round: unknown mode {mode!r}")
    # Truncating division and its remainder, as in money's bigint arithmetic.
    q = abs(num) // abs(den)
    negative = (num < 0) != (den < 0)
    if negative:
        q = -q
    r = num - q * den
    if r == 0 or mode == "trunc":
        return _check_i64(q)
    step = -1 if negative else 1
    if mode == "floor":
        return _check_i64(q - 1 if negative else q)
    if mode == "ceil":
        return _check_i64(q if negative else q + 1)
    twice, magnitude = 2 * abs(r), abs(den)
    if twice < magnitude:
        return _check_i64(q)
    if twice > magnitude or mode == "halfUp":
        return _check_i64(q + step)
    return _check_i64(q if q % 2 == 0 else q + step)


def mul_div(value: int, num: int, den: int, mode: str) -> int:
    """``value * num / den`` with an unbounded intermediate, rounded once."""
    return div_round(value * num, den, mode)


def encode(currency: str, minor: int) -> str:
    """The canonical wire form ``CUR:minor``."""
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        raise ValueError(f"encode: bad currency {currency!r}")
    return f"{currency}:{_check_i64(minor)}"


def decode(text: str) -> tuple[str, int] | None:
    """``(currency, minor)`` from the wire form, or None if it is not canonical."""
    match = _WIRE.fullmatch(text)
    if match is None or len(match.group(2).lstrip("-")) > 19:
        return None
    minor = int(match.group(2))
    if minor < I64_MIN or minor > I64_MAX:
        return None
    return match.group(1), minor
