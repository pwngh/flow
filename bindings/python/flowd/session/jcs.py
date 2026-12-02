"""RFC 8785 JSON Canonicalization Scheme.

``canonical(value)`` returns the canonical UTF-8 bytes of a JSON value made of
dicts, lists, strings, ints, floats, bools and None. Two values that are equal
as JSON give the same bytes, so the bytes can be hashed and compared.
"""

from __future__ import annotations

import json
import math
from decimal import Decimal

__all__ = ["canonical", "CanonicalError"]

_MAX_SAFE = 2**53


class CanonicalError(ValueError):
    """The value has no canonical form (NaN, infinity, a lone surrogate, a non-string key)."""


def canonical(value) -> bytes:
    parts: list[str] = []
    _write(value, parts)
    try:
        return "".join(parts).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CanonicalError("string holds a lone surrogate") from exc


def _write(value, out: list[str]) -> None:
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, str):
        out.append(_string(value))
    elif isinstance(value, int):
        out.append(str(value) if -_MAX_SAFE <= value <= _MAX_SAFE else _number(_float(value)))
    elif isinstance(value, float):
        out.append(_number(value))
    elif isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise CanonicalError(f"object key {key!r} is not a string")
        out.append("{")
        # Keys sort by their UTF-16 code units (RFC 8785 section 3.2.3).
        for i, key in enumerate(sorted(value, key=_utf16)):
            if i:
                out.append(",")
            out.append(_string(key))
            out.append(":")
            _write(value[key], out)
        out.append("}")
    elif isinstance(value, (list, tuple)):
        out.append("[")
        for i, item in enumerate(value):
            if i:
                out.append(",")
            _write(item, out)
        out.append("]")
    else:
        raise CanonicalError(f"{type(value).__name__} is not a JSON value")


def _float(value: int) -> float:
    try:
        return float(value)
    except OverflowError as exc:
        raise CanonicalError("integer is too large for a JSON number") from exc


def _utf16(key: str) -> bytes:
    try:
        return key.encode("utf-16-be")
    except UnicodeEncodeError as exc:
        raise CanonicalError("object key holds a lone surrogate") from exc


def _string(s: str) -> str:
    # json.dumps escapes exactly the characters RFC 8785 requires (quote,
    # backslash, U+0000 to U+001F, the short forms where they exist, lowercase
    # hex otherwise) once ASCII escaping is off.
    return json.dumps(s, ensure_ascii=False)


def _number(x: float) -> str:
    """Format a double the way ECMAScript's Number.prototype.toString does."""
    if math.isnan(x) or math.isinf(x):
        raise CanonicalError("NaN and infinity have no JSON form")
    if x == 0:
        return "0"
    sign = "-" if x < 0 else ""
    # repr gives the shortest digits that round-trip, as ECMAScript requires.
    # Building a Decimal from a string is exact whatever the decimal context.
    _, digits_t, exp = Decimal(repr(abs(x))).as_tuple()
    digits = "".join(map(str, digits_t))
    stripped = digits.rstrip("0")
    exp += len(digits) - len(stripped)
    digits = stripped
    k = len(digits)
    n = exp + k  # the decimal point sits after n digits
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        mantissa = digits if k == 1 else digits[0] + "." + digits[1:]
        body = f"{mantissa}e{'+' if e >= 0 else '-'}{abs(e)}"
    return sign + body
