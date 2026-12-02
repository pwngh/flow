"""Caps: calls per check with every attempt counted, max_tokens, and an
estimated input-token limit on the assembled request. Synthetic data."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from fake_model import FakeModel  # noqa: E402
from sessions import Sim, body, sse, text, tool_result, tool_use, user  # noqa: E402

from flowd.replay.caps import Budget, Caps  # noqa: E402
from flowd.replay.loop import replay  # noqa: E402

USE = {"type": "tool_use", "name": "lookup_employee", "input": {"id": "E-17"}}


def _chain(tmp_path, max_tokens=1024):
    sim = Sim(tmp_path)
    call = tool_use("toolu_1", "lookup_employee", {"id": "E-17"})
    sim.call(body([user("Is E-17 on leave?")], max_tokens=max_tokens), sse([call], "tool_use"))
    sim.call(body([user("Is E-17 on leave?"), {"role": "assistant", "content": [call]},
                   {"role": "user", "content": [tool_result("toolu_1", "E-17 is on leave until May")]}],
                  max_tokens=max_tokens), sse([text("Yes.")]))
    sim.seal()
    (chain,) = sim.derive().chains
    return chain


def test_input_cap_estimated_on_assembled_request(tmp_path):
    chain = _chain(tmp_path)
    model = FakeModel([[USE], [text("Yes.")]], token_counts=100)
    budget = Budget(Caps(model_calls=10, max_tokens=1024, input_tokens=500), model)
    out = replay(chain, model, system="A candidate prompt.", before_call=budget.before_call)
    assert out.status == "matched" and not out.capped
    # Counted on exactly what was sent: the candidate prompt, the history, the recorded result.
    assert model.counted == model.requests
    assert model.counted[1]["system"] == "A candidate prompt."
    assert model.counted[1]["messages"][2]["content"][0]["content"] == "E-17 is on leave until May"
    # Over the limit on the second, longer request: stopped before sending it.
    model = FakeModel([[USE], [text("Yes.")]], token_counts=lambda r: 100 * len(r["messages"]))
    budget = Budget(Caps(model_calls=10, max_tokens=1024, input_tokens=200), model)
    out = replay(chain, model, before_call=budget.before_call)
    assert out.status == "stopped" and out.capped and "estimated 300" in out.reason
    assert len(model.requests) == 1


def test_missing_token_count_is_inconclusive(tmp_path):
    model = FakeModel([[USE]], token_counts=None)
    out = replay(_chain(tmp_path), model, before_call=Budget(Caps(10, 1024, 500), model).before_call)
    assert out.status == "stopped" and out.capped and "unavailable" in out.reason
    assert model.requests == []


def test_retries_count_toward_call_cap(tmp_path):
    chain = _chain(tmp_path)
    model = FakeModel([RuntimeError("overloaded"), [USE], [text("Yes.")], [USE]], token_counts=100)
    budget = Budget(Caps(model_calls=3, max_tokens=1024, input_tokens=500), model)
    first = replay(chain, model, before_call=budget.before_call)  # one failed attempt
    second = replay(chain, model, before_call=budget.before_call)  # two calls
    third = replay(chain, model, before_call=budget.before_call)  # nothing left
    assert first.status == "stopped" and not first.capped
    assert second.status == "matched"
    assert third.status == "stopped" and third.capped and "3 model calls" in third.reason
    assert budget.calls == 3 and len(model.requests) == 3


def test_max_tokens_cap(tmp_path):
    model = FakeModel([[USE]], token_counts=1)
    out = replay(_chain(tmp_path / "a", max_tokens=8192), model,
                 before_call=Budget(Caps(10, 4096, 500), model).before_call)
    assert out.capped and "max_tokens 8192" in out.reason and model.requests == []


def test_caps_file(tmp_path):
    path = tmp_path / "caps.json"
    path.write_text(json.dumps({"model_calls": 900, "max_tokens": 4096, "input_tokens": 50000}))
    assert Caps.from_file(path) == Caps(900, 4096, 50000)
    path.write_text(json.dumps({"model_calls": 0, "max_tokens": 4096, "input_tokens": 50000}))
    with pytest.raises(ValueError):
        Caps.from_file(path)


def test_unusable_counts_and_limits_stop_the_replay(tmp_path):
    chain = _chain(tmp_path)
    for count in (-1, 12.5, True, "100"):
        model = FakeModel([[USE]], token_counts=count)
        out = replay(chain, model, before_call=Budget(Caps(10, 1024, 500), model).before_call)
        assert out.capped and "unusable" in out.reason and model.requests == [], count
    for limit in (None, "1024"):
        model = FakeModel([[USE]], token_counts=1)
        request = {"max_tokens": limit}
        assert "not a whole number" in Budget(Caps(10, 1024, 500), model).before_call(request)
