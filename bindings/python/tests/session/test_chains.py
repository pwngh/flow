"""Chains derived from a recorded session, and why each one may or may not be
used by the release gate. All data is synthetic."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from sessions import Sim, body, sse, text, tool_result, tool_use, user  # noqa: E402

Q = "Is employee E-17 on leave?"
CALL = tool_use("toolu_1", "lookup_employee", {"id": "E-17", "fields": ["status", "manager"]})


def _tool_loop(sim, first=None, second=None, *, results=None, answer=None, **over):
    """One question, one tool call, one final answer."""
    msgs = [user(Q)]
    sim.call(first or body(msgs, **over), sse([text("Let me check."), CALL], "tool_use"))
    msgs2 = msgs + [{"role": "assistant", "content": [text("Let me check."), CALL]},
                    {"role": "user", "content": results or [tool_result("toolu_1", "E-17: on leave until May")]}]
    sim.call(second or body(msgs2, **over), answer or sse([text("Yes, until May.")]))
    sim.seal()
    return msgs2


def _one(sim):
    d = sim.derive()
    assert len(d.chains) == 1, d
    return d.chains[0]


def test_tool_use_assembled_from_deltas(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    sim.seal()
    s = sim.read()
    assert s.status == "sealed"
    message = s.events[1]["content"]["message"]
    assert message["content"] == [text("Let me check."), CALL]
    assert message["stop_reason"] == "tool_use"
    assert s.events[1]["content"]["ok"] is True


def test_tool_result_linked_by_id(tmp_path):
    sim = Sim(tmp_path)
    _tool_loop(sim)
    c = _one(sim)
    assert c.status == "eligible", c.reasons
    (call,) = c.tool_calls
    assert (call.id, call.name, call.input) == ("toolu_1", "lookup_employee", CALL["input"])
    assert call.answered and call.result == "E-17: on leave until May" and call.is_error is False
    assert [r.request_n for r in c.rounds] == [1, 3]


def test_missing_tool_result_is_incomplete(tmp_path):
    sim = Sim(tmp_path)
    _tool_loop(sim, results=[text("never mind")])
    c = _one(sim)
    assert c.status == "ineligible"
    assert "a tool_use has no tool_result" in c.reasons


def test_chain_extends_exactly(tmp_path):
    sim = Sim(tmp_path)
    msgs2 = _tool_loop(sim)
    assert _one(sim).status == "eligible"
    # The same session again, but the answer sent back was edited.
    sim2 = Sim(tmp_path / "b")
    edited = json.loads(json.dumps(msgs2))
    edited[1]["content"][0]["text"] = "Let me look."
    _tool_loop(sim2, second=body(edited))
    c = _one(sim2)
    assert c.status == "ineligible"
    assert any("answer sent back differs" in r for r in c.reasons)


def test_side_request_kept_apart(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Answer.")]))
    # count_tokens, and a short side call that extends no chain.
    sim.call(body([user(Q)]), b'{"input_tokens": 40}', path="/v1/messages/count_tokens",
             content_type="application/json")
    assert sim.read().events[3]["content"]["json"] == {"input_tokens": 40}
    sim.call(body([{"role": "assistant", "content": "x"}, user("Title for this chat?")], model="claude-haiku-4-5"),
             sse([text("Leave check")]))
    sim.seal()
    d = sim.derive()
    assert len(d.chains) == 1 and d.chains[0].status == "eligible"
    assert d.side == [3, 5]


def test_cut_stream_is_failed_attempt(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Partial")], cut=True))
    sim.seal()
    s = sim.read()
    assert s.events[1]["content"]["ok"] is False
    c = _one(sim)
    assert c.status == "incomplete" and "the last answer did not complete" in c.reasons


def test_identical_body_after_failure_is_ambiguous(tmp_path):
    sim = Sim(tmp_path)
    b = body([user(Q)])
    sim.call(b, sse([text("Partial")], cut=True))
    sim.call(b, sse([text("Whole answer.")]))
    sim.call(b, sse([text("Whole answer.")]))  # and again, later
    sim.seal()
    first, *later = sim.derive().chains
    assert first.status == "incomplete"
    assert [c.status for c in later] == ["ineligible", "ineligible"]
    assert all(c.reasons[0].startswith("ambiguous") for c in later)
    # Mid-chain: the round that failed is sent again unchanged.
    sim = Sim(tmp_path / "b")
    msgs2 = [user(Q), {"role": "assistant", "content": [text("Let me check."), CALL]},
             {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    sim.call(body(msgs2), status=529, answer=b'{"type":"error","error":{"type":"overloaded_error"}}',
             content_type="application/json")
    sim.call(body(msgs2), sse([text("Yes.")]))
    sim.seal()
    c = _one(sim)
    assert c.status == "ineligible" and c.reasons[0].startswith("ambiguous")
    assert c.rounds[1].attempts == [3] and c.rounds[1].ok


def test_compaction_and_inserted_text_ineligible(tmp_path):
    sim = Sim(tmp_path)
    reminder = [tool_result("toolu_1", "E-17: on leave until May"), text("<system-reminder>synthetic</system-reminder>")]
    _tool_loop(sim, results=reminder)
    c = _one(sim)
    assert c.status == "ineligible" and "inserted content: text beside the tool results" in c.reasons

    sim = Sim(tmp_path / "b")
    msgs = [user(Q)]
    sim.call(body(msgs), sse([text("Let me check."), CALL], "tool_use"))
    full = msgs + [{"role": "assistant", "content": [text("Let me check."), CALL]},
                   {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]
    sim.call(body(full + [user("Summarize the conversation.")]), sse([text("Summary.")]), request_class="compaction")
    sim.seal()
    c = _one(sim)
    assert c.status == "ineligible" and "compaction" in c.reasons


def test_changed_settings_ineligible(tmp_path):
    sim = Sim(tmp_path)
    msgs = [user(Q)]
    sim.call(body(msgs, temperature=0.2), sse([text("Let me check."), CALL], "tool_use"))
    msgs2 = msgs + [{"role": "assistant", "content": [text("Let me check."), CALL]},
                    {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]
    sim.call(body(msgs2, temperature=0.7), sse([text("Yes.")]))
    sim.seal()
    c = _one(sim)
    assert c.status == "ineligible" and "settings changed: temperature" in c.reasons


def test_server_tool_rejected(tmp_path):
    for over in ({"tools": [{"type": "web_search_20250305", "name": "web_search"}]},
                 {"mcp_servers": [{"type": "url", "url": "https://mcp.example.com", "name": "x"}]}):
        sim = Sim(tmp_path / str(len(over)) / next(iter(over)))
        sim.call(body([user(Q)], **over), sse([text("Answer.")]))
        sim.seal()
        c = _one(sim)
        assert c.status == "rejected", c.reasons
    # An answer with a server-executed block.
    sim = Sim(tmp_path / "answer")
    block = {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "x"}}
    sim.call(body([user(Q)]), sse([block, text("Found it.")]))
    sim.seal()
    c = _one(sim)
    assert c.status == "rejected" and c.reasons == ["answer has a server_tool_use block"]
    # Client tools Anthropic defines are not server tools.
    sim = Sim(tmp_path / "client")
    sim.call(body([user(Q)], tools=[{"type": "bash_20250124", "name": "bash"}]), sse([text("Ok.")]))
    sim.seal()
    assert _one(sim).status == "eligible"


def test_image_or_file_block_rejected(tmp_path):
    sim = Sim(tmp_path)
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}
    _tool_loop(sim, results=[tool_result("toolu_1", [image])])
    c = _one(sim)
    assert c.status == "rejected" and "has image content; only text is accepted" in c.reasons


def test_model_change_within_chain_ineligible(tmp_path):
    sim = Sim(tmp_path)
    msgs = [user(Q)]
    sim.call(body(msgs), sse([text("Let me check."), CALL], "tool_use"))
    msgs2 = msgs + [{"role": "assistant", "content": [text("Let me check."), CALL]},
                    {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]
    sim.call(body(msgs2, model="claude-opus-4-5"), sse([text("Yes.")]))
    sim.seal()
    c = _one(sim)
    assert c.status == "ineligible" and c.reasons == ["the model changed within the chain"]


def test_cache_control_moves_ignored(tmp_path):
    sim = Sim(tmp_path)
    marker = {"type": "ephemeral"}
    first = [{"role": "user", "content": [dict(text(Q), cache_control=marker)]}]
    sim.call(body(first), sse([text("Let me check."), CALL], "tool_use"))
    # Round two: the marker moved from the question to the tool result.
    msgs2 = [{"role": "user", "content": [text(Q)]},
             {"role": "assistant", "content": [text("Let me check."), CALL]},
             {"role": "user", "content": [dict(tool_result("toolu_1", "on leave"), cache_control=marker)]}]
    sim.call(body(msgs2), sse([text("Yes.")]))
    sim.seal()
    assert _one(sim).status == "eligible"


def test_usage_kept_as_reported(tmp_path):
    sim = Sim(tmp_path)
    usage = {"input_tokens": 1200, "output_tokens": 1, "cache_creation_input_tokens": 300,
             "cache_read_input_tokens": 900, "cache_creation": {"ephemeral_5m_input_tokens": 300},
             "server_tool_use": {"web_search_requests": 0}}
    sim.call(body([user(Q)]), sse([text("Answer.")], usage=usage))
    sim.seal()
    got = sim.read().events[1]["content"]["message"]["usage"]
    assert got == {**usage, "output_tokens": 17}
    assert all(type(v) is int for v in got.values() if not isinstance(v, dict))


def test_lost_copy_makes_chain_incomplete(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Answer.")]))
    sim.lose()
    sim.seal()
    s = sim.read()
    assert s.status == "invalid"
    assert s.gaps == [{"t": "gap", "reason": "copies were lost before reaching the recorder", "from": 3, "to": 3}]
    c = _one(sim)
    assert c.status == "incomplete" and "the session file is invalid" in c.reasons


def test_continuation_picks_its_own_chain(tmp_path):
    # The same question twice; each answer asks for a different tool call.
    sim = Sim(tmp_path)
    call_a = tool_use("toolu_a", "lookup_employee", {"id": "E-1"})
    call_b = tool_use("toolu_b", "lookup_employee", {"id": "E-2"})
    sim.call(body([user(Q)]), sse([call_a], "tool_use"))
    sim.call(body([user(Q)]), sse([call_b], "tool_use"))
    for call in (call_a, call_b):
        msgs = [user(Q), {"role": "assistant", "content": [call]},
                {"role": "user", "content": [tool_result(call["id"], "on leave")]}]
        sim.call(body(msgs), sse([text("Yes.")]))
    sim.seal()
    a, b = sim.derive().chains
    assert (a.status, b.status) == ("eligible", "eligible"), (a.reasons, b.reasons)
    assert [t.id for t in a.tool_calls] == ["toolu_a"] and [t.id for t in b.tool_calls] == ["toolu_b"]


def test_edited_first_message_found_by_tool_ids(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    msgs = [user("An edited question."), {"role": "assistant", "content": [text("Let me check."), CALL]},
            {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]
    sim.call(body(msgs), sse([text("Yes.")]))
    sim.seal()
    d = sim.derive()
    assert len(d.chains) == 1 and d.side == []
    assert d.chains[0].status == "ineligible" and "edited history: an earlier message changed" in d.chains[0].reasons


def test_compacted_context_header_ineligible(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user("Summary of the earlier conversation.")]), headers=[("x-claude-code-context-compacted", "1")])
    sim.seal()
    c = _one(sim)
    assert c.status == "ineligible" and c.reasons == ["compaction"]


def test_background_call_never_starts_a_chain(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user("Write a five-word title.")], model="claude-haiku-4-5"), request_class="auxiliary")
    sim.seal()
    d = sim.derive()
    assert d.chains == [] and d.side == [1]


def test_cache_control_inside_tool_input_counts(tmp_path):
    sim = Sim(tmp_path)
    call = tool_use("toolu_1", "set_policy", {"cache_control": "off"})
    sim.call(body([user(Q)]), sse([call], "tool_use"))
    edited = dict(call, input={"cache_control": "on"})
    msgs = [user(Q), {"role": "assistant", "content": [edited]},
            {"role": "user", "content": [tool_result("toolu_1", "done")]}]
    sim.call(body(msgs), sse([text("Done.")]))
    sim.seal()
    c = _one(sim)
    assert c.status == "ineligible"
    assert "edited history: the answer sent back differs from the one received" in c.reasons


def test_system_cache_marker_moves_ignored_and_null_differs(tmp_path):
    system = [{"type": "text", "text": "Synthetic HR assistant."}]
    marked = [dict(system[0], cache_control={"type": "ephemeral"})]
    msgs2 = [user(Q), {"role": "assistant", "content": [text("Let me check."), CALL]},
             {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]
    sim = Sim(tmp_path)
    sim.call(body([user(Q)], system=marked), sse([text("Let me check."), CALL], "tool_use"))
    sim.call(body(msgs2, system=system), sse([text("Yes.")]))
    sim.seal()
    assert _one(sim).status == "eligible"
    sim = Sim(tmp_path / "b")
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    sim.call(body(msgs2, temperature=None), sse([text("Yes.")]))
    sim.seal()
    assert _one(sim).reasons == ["settings changed: temperature"]


def test_media_in_answer_rejected_not_in_tool_input(tmp_path):
    call = tool_use("toolu_1", "upload", {"type": "file", "name": "notes.txt"})
    sim = Sim(tmp_path / "b")
    sim.call(body([user(Q)]), sse([call], "tool_use"))
    msgs = [user(Q), {"role": "assistant", "content": [call]},
            {"role": "user", "content": [tool_result("toolu_1", "uploaded")]}]
    sim.call(body(msgs), sse([text("Uploaded.")]))
    sim.seal()
    assert _one(sim).status == "eligible"
    sim = Sim(tmp_path / "c")
    doc = {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "x"}}
    sim.call(body([user(Q)]), sse([text("Here.")]))
    sim.seal()
    s = sim.read()
    s.events[1]["content"]["message"]["content"].append(doc)
    from flowd.session.chains import derive
    assert derive(s).chains[0].status == "rejected"


def test_unanswered_call_without_results_message_is_incomplete(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    msgs = [user(Q), {"role": "assistant", "content": [text("Let me check."), CALL]}]
    sim.call(body(msgs), sse([text("Yes.")]))
    sim.seal()
    c = _one(sim)
    assert c.status == "incomplete" and c.reasons == ["a tool_use has no tool_result"]


def test_malformed_continuation_does_not_crash(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    msgs = [user(Q), {"role": "assistant", "content": [text("Let me check."), CALL]}, None]
    sim.call(body(msgs), status=400, answer=b'{"type":"error"}', content_type="application/json")
    sim.seal()
    c = _one(sim)
    assert "inserted content: the message after the answer holds no tool results" in c.reasons


def test_tool_input_that_is_not_json_fails_the_attempt(tmp_path):
    sim = Sim(tmp_path)
    raw = sse([CALL], "tool_use").replace(b'"partial_json": "{\\"id', b'"partial_json": "{{\\"id')
    assert raw != sse([CALL], "tool_use")
    sim.call(body([user(Q)]), raw)
    sim.seal()
    assert sim.read().events[1]["content"]["ok"] is False


def test_later_turn_after_two_ended_chains_is_side(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Yes.")]))
    sim.call(body([user(Q)]), sse([text("Yes.")]))
    sim.call(body([user(Q), {"role": "assistant", "content": [text("Yes.")]}, user("Until when?")]))
    sim.seal()
    d = sim.derive()
    assert [c.status for c in d.chains] == ["eligible", "eligible"] and d.side == [5]


def test_same_messages_with_another_body_do_not_replace_the_round(tmp_path):
    sim = Sim(tmp_path)
    msgs2 = [user(Q), {"role": "assistant", "content": [text("Let me check."), CALL]},
             {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    sim.call(body(msgs2), sse([text("Yes.")], cut=True))
    sim.call(body(msgs2, metadata={"user_id": "synthetic-user"}), sse([text("Yes.")]))
    sim.seal()
    c = _one(sim)
    assert "ambiguous: the same messages were sent again with a different body" in c.reasons
    assert c.rounds[1].request_n == 3 and c.rounds[1].attempts == []


def test_compaction_marks_the_chain_of_its_prompt(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    sim.call(body([user("Summary: the user asked about E-17.")]), sse([text("Checking again.")]),
             headers=[("x-claude-code-context-compacted", "1")])
    sim.seal()
    first, second = sim.derive().chains
    assert "compaction" in first.reasons and second.reasons == ["compaction"]


def test_background_call_matching_a_chain_stays_apart(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    msgs2 = [user(Q), {"role": "assistant", "content": [text("Let me check."), CALL]},
             {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]
    sim.call(body(msgs2), sse([text("Yes.")]), request_class="auxiliary")
    sim.seal()
    d = sim.derive()
    assert d.side == [3] and d.chains[0].status == "incomplete"


def test_top_level_cache_marker_ignored(tmp_path):
    sim = Sim(tmp_path)
    _tool_loop(sim, first=body([user(Q)], cache_control={"type": "ephemeral"}))
    assert _one(sim).status == "eligible"


def test_edited_follow_up_with_an_image_is_rejected(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}
    msgs = [user(Q), {"role": "assistant", "content": [text("Edited."), CALL]},
            {"role": "user", "content": [tool_result("toolu_1", [image])]}]
    sim.call(body(msgs), sse([text("Yes.")]))
    sim.seal()
    assert _one(sim).status == "rejected"


def test_unreadable_event_data_fails_the_attempt(tmp_path):
    sim = Sim(tmp_path)
    raw = sse([text("Answer.")]).replace(b'"type": "text_delta"', b'"type": text_delta"', 1)
    sim.call(body([user(Q)]), raw)
    sim.seal()
    assert sim.read().events[1]["content"]["ok"] is False


def test_empty_json_answer_kept(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), b"{}", path="/v1/messages/count_tokens", content_type="application/json")
    sim.seal()
    assert sim.read().events[1]["content"]["json"] == {}


def test_odd_tool_ids_do_not_crash(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    odd = {"type": "tool_use", "id": [], "name": "x", "input": {}}
    sim.call(body([user("Other."), {"role": "assistant", "content": [odd]}, user("?")]), status=400,
             answer=b'{"type":"error"}', content_type="application/json")
    sim.seal()
    assert sim.derive().side == [3]


def test_compaction_leaves_other_agents_chains_alone(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    sim.call(body([user("Another question.")]), sse([text("Checking."), tool_use("toolu_2", "lookup_employee",
                                                                                    {"id": "E-2"})], "tool_use"))
    sim.call(body([user("Summary.")]), sse([text("Ok.")]), headers=[("x-claude-code-context-compacted", "1")])
    sim.seal()
    first, second, third = sim.derive().chains
    # Two open chains share the prompt id, so neither is named by it.
    assert "compaction" not in first.reasons and "compaction" not in second.reasons
    assert third.reasons == ["compaction"]


def test_tool_ids_name_the_origin_over_a_shared_history(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    sim.call(body([user(Q)]), sse([text("Yes.")]))  # the same question again, answered at once
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}
    msgs = [user(Q), {"role": "assistant", "content": [text("Edited."), CALL]},
            {"role": "user", "content": [tool_result("toolu_1", [image])]}]
    sim.call(body(msgs), sse([text("Yes.")]))
    sim.seal()
    first, second = sim.derive().chains
    assert first.status == "rejected" and second.status == "eligible"


def test_compaction_named_by_transcript_spares_the_prompts_other_chain(tmp_path):
    sim = Sim(tmp_path)
    sub = [("x-claude-code-agent-id", "sub-1")]
    call_b = tool_use("toolu_b", "lookup_employee", {"id": "E-2"})
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))  # A: main agent, open
    sim.call(body([user("Subtask.")]), sse([call_b], "tool_use"), headers=sub)  # B: a subagent, open
    msgs = [user("Subtask."), {"role": "assistant", "content": [call_b]},
            {"role": "user", "content": [tool_result("toolu_b", "found")]}, user("Summarize.")]
    # The transcript names B; prompt and agent alone would name A.
    sim.call(body(msgs), sse([text("Summary.")]), request_class="compaction")
    sim.seal()
    a, b = sim.derive().chains
    assert "compaction" in b.reasons and "compaction" not in a.reasons


def test_replaced_transcript_marks_the_one_open_chain_of_its_prompt(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))
    sim.call(body([user("Summary.")]), sse([text("Checking.")]), headers=[("x-claude-code-context-compacted", "1")])
    sim.seal()
    a, b = sim.derive().chains
    assert "compaction" in a.reasons and b.reasons == ["compaction"]


def test_compaction_of_an_ended_chain_marks_no_other(tmp_path):
    sim = Sim(tmp_path)
    sub = [("x-claude-code-agent-id", "sub-1")]
    sim.call(body([user(Q)]), sse([text("Let me check."), CALL], "tool_use"))  # A: open
    sim.call(body([user("Subtask.")]), sse([text("Done.")]), headers=sub)  # B: ended
    msgs = [user("Subtask."), {"role": "assistant", "content": [text("Done.")]}, user("Summarize.")]
    sim.call(body(msgs), sse([text("Summary.")]), request_class="compaction")
    sim.seal()
    a, b = sim.derive().chains
    assert "compaction" not in a.reasons and b.status == "eligible"
