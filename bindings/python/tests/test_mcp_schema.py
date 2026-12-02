"""flowd.contrib.mcp: what the IR alone says about each MCP tool.

These need no MCP SDK. ``test_mcp.py`` drives the server with a real client.
"""

import json
from pathlib import Path

import pytest

from flowd import FlowdError
from flowd.contrib.mcp import flow_effects, flow_tools

FIXTURES = Path(__file__).parent / "fixtures"


def _ir(name):
    return str(FIXTURES / f"{name}.ir.json")


def _tool(ir, name):
    return next(t for t in flow_tools(ir) if t["name"] == name)


# -- derived from the IR alone ------------------------------------------------

def test_effects_are_listed_in_call_order():
    assert flow_effects(_ir("onboard"), "onboard") == [
        {"tool": "credit_check", "level": "deterministic"},
        {"tool": "record_decision", "level": "mutation"},
    ]


def test_model_effect_carries_its_model():
    assert flow_effects(_ir("score"), "score") == [
        {"tool": "risk_check", "level": "model", "model": "risk-v1"}
    ]


def test_unknown_flow_is_a_key_error():
    with pytest.raises(KeyError):
        flow_effects(_ir("score"), "nope")


def test_flow_reaching_a_mutation_is_not_read_only():
    assert _tool(_ir("onboard"), "onboard")["read_only"] is False
    assert _tool(_ir("gate"), "gate")["read_only"] is False


def test_flow_without_a_mutation_is_read_only():
    assert _tool(_ir("score"), "score")["read_only"] is True
    assert _tool(_ir("triage"), "triage")["read_only"] is True


def test_record_input_is_the_argument_object():
    t = _tool(_ir("onboard"), "onboard")
    assert t["wrapped"] is False
    assert t["input_schema"] == {
        "type": "object",
        "properties": {"id": {"type": "string"}, "amount": {"type": "integer"}},
        "required": ["id", "amount"],
        "additionalProperties": False,
    }


def test_scalar_input_is_wrapped_in_one_property():
    t = _tool(_ir("triage"), "triage")
    assert t["wrapped"] is True
    assert t["input_schema"]["properties"] == {"input": {"type": "integer"}}
    assert t["input_schema"]["required"] == ["input"]


def test_output_schema_carries_the_declared_output_type():
    out = _tool(_ir("onboard"), "onboard")["output_schema"]["properties"]["output"]
    assert out["properties"] == {"approved": {"type": "boolean"}, "score": {"type": "integer"}}


def test_record_tools_follow_the_flows():
    assert [t["name"] for t in flow_tools(_ir("score"))] == [
        "score", "flow_trace", "flow_replay", "flow_resume",
    ]


def test_flow_named_like_a_builtin_is_refused():
    ir = json.loads(Path(_ir("score")).read_text())
    ir["flows"][0]["name"] = "flow_trace"
    with pytest.raises(FlowdError):
        flow_tools(ir)


def test_named_parameters_become_one_argument_each():
    t = _tool(_ir("ledger"), "transfer")
    assert t["wrapped"] is False
    assert t["input_schema"]["properties"] == {
        "account": {"type": "string"},
        "amount": {"type": "integer"},
        "memo": {"type": "string"},
    }
    assert t["input_schema"]["required"] == ["account", "amount", "memo"]


def test_a_flow_inherits_the_effects_of_its_subflows():
    assert flow_effects(_ir("ledger"), "transfer") == [
        {"tool": "read_balance", "level": "deterministic"},
        {"tool": "post_entry", "level": "mutation"},
    ]
    assert _tool(_ir("ledger"), "transfer")["read_only"] is False
    assert _tool(_ir("ledger"), "balance")["read_only"] is True
    assert _tool(_ir("ledger"), "post")["read_only"] is False


def test_an_undeclared_tool_counts_as_a_mutation():
    ir = json.loads(Path(_ir("score")).read_text())
    ir["tools"] = []
    assert flow_effects(ir, "score") == [{"tool": "risk_check", "level": "mutation"}]


def test_an_unknown_effect_level_is_not_read_only():
    ir = json.loads(Path(_ir("score")).read_text())
    ir["tools"][0]["effect"] = {"level": "external"}
    assert _tool(ir, "score")["read_only"] is False
