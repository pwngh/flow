"""The replay loop with a fake model: fixtures by occurrence, results linked
to the candidate's ids, divergence and stops. Synthetic data only."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from fake_model import FakeModel  # noqa: E402
from sessions import Sim, body, sse, text, tool_result, tool_use, user  # noqa: E402

from flowd.replay.loop import Unreplayable, prepare, replay  # noqa: E402

Q = "Is E-17 on leave, and who is their manager?"


def lookup(id_, n):
    return tool_use(f"toolu_rec_{n}", "lookup_employee", {"id": id_})


def _chain(tmp_path, rounds, final="E-17 is on leave; their manager is E-02.", **over):
    """A recorded chain: ``rounds`` is a list of (calls, results) per turn."""
    sim = Sim(tmp_path)
    msgs = [user(Q)]
    for calls, results in rounds:
        sim.call(body(list(msgs), **over), sse([text("Checking."), *calls], "tool_use"))
        msgs += [{"role": "assistant", "content": [text("Checking."), *calls]},
                 {"role": "user", "content": [tool_result(c["id"], r, is_error=e) for c, (r, e) in zip(calls, results)]}]
    sim.call(body(list(msgs), **over), sse([text(final)]))
    sim.seal()
    (c,) = sim.derive().chains
    assert c.status == "eligible", c.reasons
    return c


def _use(name, input_):
    return {"type": "tool_use", "name": name, "input": input_}


def test_fixture_served_by_occurrence(tmp_path):
    # The same call twice, with different recorded results each time.
    chain = _chain(tmp_path, [([lookup("E-17", 1)], [("first: active", False)]),
                              ([lookup("E-17", 2)], [("second: on leave", False)])])
    model = FakeModel([[_use("lookup_employee", {"id": "E-17"})], [_use("lookup_employee", {"id": "E-17"})],
                       [text("On leave.")]])
    out = replay(chain, model)
    assert out.status == "matched" and out.model_calls == 3
    served = [m["content"][0]["content"] for m in model.requests[-1]["messages"][2::2]]
    assert served == ["first: active", "second: on leave"]


def test_results_linked_to_candidate_ids_and_batched_per_turn(tmp_path):
    chain = _chain(tmp_path, [([lookup("E-17", 1), lookup("E-02", 2)], [("on leave", False), ("manager", False)])])
    model = FakeModel([[_use("lookup_employee", {"id": "E-17"}), _use("lookup_employee", {"id": "E-02"})],
                       [text("Done.")]])
    out = replay(chain, model)
    assert out.status == "matched"
    second = model.requests[1]["messages"]
    assert len(second) == 3  # the question, the answer, one message with both results
    ids = [b["id"] for b in second[1]["content"] if b["type"] == "tool_use"]
    assert ids == ["toolu_candidate_1", "toolu_candidate_2"]
    assert [b["tool_use_id"] for b in second[2]["content"]] == ids
    assert [b["content"] for b in second[2]["content"]] == ["on leave", "manager"]
    # The candidate saw the captured system prompt, tools and settings.
    assert model.requests[0]["system"] == chain.rounds[0].body["system"]
    assert model.requests[0]["tools"] == chain.rounds[0].body["tools"]
    assert "stream" not in model.requests[0]


def test_is_error_kept(tmp_path):
    chain = _chain(tmp_path, [([lookup("E-99", 1)], [("no such employee", True)])])
    model = FakeModel([[_use("lookup_employee", {"id": "E-99"})], [text("Not found.")]])
    assert replay(chain, model).status == "matched"
    (result,) = model.requests[1]["messages"][2]["content"]
    assert result["is_error"] is True and result["content"] == "no such employee"


def test_no_fixture_stops_as_divergence(tmp_path):
    chain = _chain(tmp_path, [([lookup("E-17", 1)], [("on leave", False)])])
    model = FakeModel([[_use("lookup_employee", {"id": "E-18"})], [text("never asked")]])
    out = replay(chain, model)
    assert out.status == "diverged" and out.step == 0
    assert out.asked.name == "lookup_employee" and out.asked.input == {"id": "E-18"}
    assert out.model_calls == 1  # it stopped there: no tool, no further model call


def test_reorder_with_all_fixtures_is_divergence(tmp_path):
    chain = _chain(tmp_path, [([lookup("E-17", 1)], [("on leave", False)]),
                              ([lookup("E-02", 2)], [("manager", False)])])
    model = FakeModel([[_use("lookup_employee", {"id": "E-02"})], [_use("lookup_employee", {"id": "E-17"})],
                       [text("Done.")]])
    out = replay(chain, model)
    assert out.status == "diverged" and out.step == 0
    # A skipped call is a divergence too, though every call found a fixture.
    model = FakeModel([[_use("lookup_employee", {"id": "E-17"})], [text("Done early.")]])
    out = replay(chain, model)
    assert out.status == "diverged" and out.step == 1 and out.asked is None


def test_cut_off_answer_is_stopped(tmp_path):
    chain = _chain(tmp_path, [([lookup("E-17", 1)], [("on leave", False)])])
    cut = {"type": "message", "role": "assistant", "content": [text("On le")], "stop_reason": "max_tokens"}
    out = replay(chain, FakeModel([[_use("lookup_employee", {"id": "E-17"})], cut]))
    assert out.status == "stopped" and "max_tokens" in out.reason
    out = replay(chain, FakeModel([RuntimeError("overloaded")]))
    assert out.status == "stopped" and "failed" in out.reason
    full = dict(cut, stop_reason="model_context_window_exceeded")
    assert replay(chain, FakeModel([full])).status == "stopped"


def test_arguments_with_no_canonical_form_stop_the_replay(tmp_path):
    chain = _chain(tmp_path, [([lookup("E-17", 1)], [("on leave", False)])])
    out = replay(chain, FakeModel([[_use("lookup_employee", {"id": "\ud800"})]]))
    assert out.status == "stopped" and "canonical" in out.reason


def test_candidate_model_or_system_prompt(tmp_path):
    chain = _chain(tmp_path, [([lookup("E-17", 1)], [("on leave", False)])])
    request = prepare(chain, model="claude-candidate-1", system="A changed synthetic prompt.")
    assert request["model"] == "claude-candidate-1" and request["system"] == "A changed synthetic prompt."
    assert request["messages"] == [chain.rounds[0].body["messages"][0]]


def test_unsupported_setting_rejected(tmp_path):
    chain = _chain(tmp_path, [([lookup("E-17", 1)], [("on leave", False)])], container="cntr_synthetic")
    with pytest.raises(Unreplayable, match="container"):
        prepare(chain)


def test_a_result_recorded_without_content_is_sent_without_content(tmp_path):
    sim = Sim(tmp_path)
    call = lookup("E-17", 1)
    sim.call(body([user(Q)]), sse([call], "tool_use"))
    sim.call(body([user(Q), {"role": "assistant", "content": [call]},
                   {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_rec_1"}]}]),
             sse([text("Done.")]))
    sim.seal()
    (chain,) = sim.derive().chains
    model = FakeModel([[_use("lookup_employee", {"id": "E-17"})], [text("Done.")]])
    assert replay(chain, model).status == "matched"
    (result,) = model.requests[1]["messages"][2]["content"]
    assert "content" not in result
