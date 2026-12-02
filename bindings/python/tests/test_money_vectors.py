"""The Python money carrier against @pwngh/money's conformance vectors."""

import hashlib
import json
from pathlib import Path

import pytest

from flowd.money import core

VECTORS = Path(__file__).resolve().parents[3] / "conformance" / "money"
FAMILIES = {"exp", "div", "muldiv", "enc", "dec"}  # what this carrier implements


def _pin():
    return dict(line.split(" ", 1) for line in (VECTORS / "PIN").read_text().splitlines() if line)


def _vectors():
    return json.loads((VECTORS / "money.vectors.json").read_text())


def test_vectors_match_pin():
    pin = _pin()
    assert pin["package"] == "@pwngh/money" and pin["version"] == "0.3.0"
    assert pin["commit"] == "5c7d680"
    assert hashlib.sha256((VECTORS / "money.vectors.json").read_bytes()).hexdigest() == pin["sha256"]


def _raises(fn):
    try:
        fn()
    except (ArithmeticError, ValueError):  # zero divisor, overflow, bad input
        return True
    return False


def _check(v):
    kind = v[0]
    if kind == "exp":
        assert core.exponent(v[1]) == v[2]
        return
    if kind == "dec":
        got = core.decode(v[1])
        assert (None if got is None else core.encode(*got)) == v[2]
        return
    if kind == "enc":
        run = lambda: core.encode(v[1], int(v[2]))  # noqa: E731
        want = v[3]
    elif kind == "div":
        run = lambda: core.div_round(int(v[1]), int(v[2]), v[3])  # noqa: E731
        want = v[4]
    else:  # muldiv
        run = lambda: core.mul_div(int(v[1]), int(v[2]), int(v[3]), v[4])  # noqa: E731
        want = v[5]
    if want == "throws":
        assert _raises(run)
    else:
        got = run()
        assert got == (want if kind == "enc" else int(want))


CASES = [v for v in _vectors() if v[0] in FAMILIES]


@pytest.mark.parametrize("vector", CASES, ids=[json.dumps(v) for v in CASES])
def test_vector(vector):
    _check(vector)


def test_every_family_is_covered():
    # 95 vectors in the five families at 5c7d680; a new pin must not lose any.
    assert {v[0] for v in CASES} == FAMILIES
    assert len(CASES) == 95
