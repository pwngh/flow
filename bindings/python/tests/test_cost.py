"""Cost estimates: usage summed exactly, divided and rounded once."""

import hashlib
import json
from pathlib import Path

import pytest

from flowd.money import PriceTable, estimate_cost

CASES = json.loads((Path(__file__).resolve().parents[3] / "conformance" / "money"
                    / "cost.cases.json").read_text())


def _table(**overrides):
    return PriceTable.from_bytes(json.dumps({**CASES["table"], **overrides}).encode())


def _calls(case):
    return [tuple(call) for call in case["calls"]]


def test_summed_then_rounded_once():
    # Two calls of 0.6 minor units each: rounding each call would give 2.
    cost = estimate_cost([("model-cent", {"input_tokens": 600_000})] * 2, _table())
    assert (cost.status, cost.minor, cost.wire) == ("estimated", 1, "USD:1")


@pytest.mark.parametrize("case", CASES["cases"], ids=[c["name"] for c in CASES["cases"]])
def test_shared_case(case):
    cost = estimate_cost(_calls(case), _table())
    assert cost.status == case["want"]["status"]
    if cost.status == "estimated":
        assert cost.wire == case["want"]["wire"] and cost.reason is None
    else:
        assert cost.minor is None and cost.wire is None and cost.reason


def test_unknown_says_why():
    cost = estimate_cost([("model-cent", {"input_tokens": 10, "output_tokens": 5})], _table())
    assert cost.reason == "no price for output_tokens on model-cent"


def test_cost_names_table_version_and_hash(tmp_path):
    path = tmp_path / "prices.json"
    data = json.dumps(CASES["table"]).encode()
    path.write_bytes(data)
    cost = estimate_cost([], PriceTable.load(path))
    assert cost.table_version == "synthetic-1"
    assert cost.table_sha256 == hashlib.sha256(data).hexdigest()


def test_table_cannot_change_under_its_hash():
    table = _table()
    with pytest.raises(TypeError):
        table.models["model-a"]["input_tokens"] = 1
    with pytest.raises(TypeError):
        table.models["model-z"] = {}


def test_total_outside_64_bits_raises():
    table = _table(per_tokens=1, models={"m": {"input_tokens": 2}})
    with pytest.raises(OverflowError):
        estimate_cost([("m", {"input_tokens": 2**62})], table)


@pytest.mark.parametrize("bad", [
    {"per_tokens": 0},
    {"per_tokens": 1.5},
    {"currency": "usd"},
    {"version": 3},
    {"models": {"m": {"input_tokens": 0.3}}},
    {"models": {"m": {"input_tokens": -1}}},
    {"models": {"m": {"input_tokens": True}}},
])
def test_bad_table_refused(bad):
    with pytest.raises(ValueError):
        _table(**bad)
