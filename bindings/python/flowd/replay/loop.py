"""The replay loop.

1. Send the captured system prompt (or the candidate's), the first user
   message, the client-side tools and the captured settings to the model.
2. For each ``tool_use`` in the answer, serve the k-th recorded result of
   that exact call, as a ``tool_result`` linked to the candidate's own
   ``tool_use`` id, with the recorded content and error flag. All results
   of one turn go back together in the next user message.
3. Repeat until the model answers without a tool request.

A call with no recorded result stops the replay there: it diverged. An
answer cut off by the output limit, or a failed model call, stops it. The
calls are then compared with the recording's, apart from fixture lookup.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from ..session.jcs import CanonicalError
from .compare import first_difference
from .fixtures import Call, FixtureBook

# Body fields the replay sends as captured. Any other field means a setting
# the replay can't promise to reproduce, so the chain is not replayed.
SUPPORTED = {
    "model", "system", "messages", "tools", "tool_choice", "max_tokens", "temperature", "top_p", "top_k",
    "thinking", "stop_sequences", "metadata", "stream", "cache_control",
}


# Stop reasons that mean the answer was cut off, not finished.
CUT_OFF = {"max_tokens", "model_context_window_exceeded"}


class Unreplayable(ValueError):
    """The chain uses something the replay can't reproduce."""


@dataclass
class Outcome:
    status: str  # matched, diverged, stopped
    reason: str = ""
    # For a call with no recorded result: the index of that call. For a
    # sequence that differs once every call was served: the index of the
    # first call that differs from the recording.
    step: int | None = None
    asked: Call | None = None  # the call the candidate asked for there, if any
    calls: list[Call] = field(default_factory=list)
    model_calls: int = 0
    answer: dict | None = None  # the last answer
    capped: bool = False  # stopped by a cap or a missing token count: the check is inconclusive


def prepare(chain, *, model: str | None = None, system=None) -> dict:
    """The first request of a replay of ``chain``, with the candidate's
    model or system prompt if given."""
    if not chain.eligible:
        raise Unreplayable(f"the chain is {chain.status}")
    body = chain.rounds[0].body
    unsupported = sorted(set(body) - SUPPORTED)
    if unsupported:
        raise Unreplayable("unsupported settings: " + ", ".join(unsupported))
    request = copy.deepcopy({k: v for k, v in body.items() if k != "stream"})
    request["messages"] = request["messages"][:1]
    if model is not None:
        request["model"] = model
    if system is not None:
        request["system"] = system
    return request


def replay(chain, client, *, model: str | None = None, system=None, before_call=None) -> Outcome:
    """Replay one eligible chain. ``client.create(request)`` returns a
    Messages answer as a dict. ``before_call(request)``, if given, runs
    before every model call and may stop the replay by returning a reason."""
    request = prepare(chain, model=model, system=system)
    book = FixtureBook.from_chain(chain)
    seen: dict[tuple, int] = {}
    calls: list[Call] = []
    out = Outcome("stopped")
    while True:
        if before_call is not None:
            reason = before_call(request)
            if reason:
                out.reason, out.capped = reason, True
                break
        out.model_calls += 1
        try:
            answer = client.create(copy.deepcopy(request))
        except Exception as exc:  # the model API failed: stopped, not diverged
            out.reason = f"the model call failed ({type(exc).__name__})"
            break
        out.answer = answer
        if answer.get("stop_reason") in CUT_OFF:
            out.reason = f"an answer was cut off ({answer.get('stop_reason')})"
            break
        uses = [b for b in answer.get("content") or [] if isinstance(b, dict) and b.get("type") == "tool_use"]
        if not uses:
            out.status = "matched"
            break
        results = []
        for use in uses:
            call = Call(use.get("name"), use.get("input"))
            try:
                key = call.key
            except CanonicalError:
                out.reason = f"call {len(calls) + 1} has arguments with no canonical JSON form"
                break
            k = seen.get(key, 0)
            seen[key] = k + 1
            calls.append(call)
            fixture = book.get(call, k)
            if fixture is None:
                out.status, out.step, out.asked = "diverged", len(calls) - 1, call
                out.reason = f"no recorded result for call {len(calls)}: {call.name}"
                break
            result = {"type": "tool_result", "tool_use_id": use.get("id")}
            if fixture.content is not None:  # recorded without content: sent without content
                result["content"] = fixture.content
            if fixture.is_error:
                result["is_error"] = True
            results.append(result)
        if out.status == "diverged" or out.reason:
            break
        request["messages"].append({"role": "assistant", "content": answer.get("content")})
        request["messages"].append({"role": "user", "content": results})
    out.calls = calls
    if out.status == "matched":
        diff = first_difference(book.recorded, calls)
        if diff is not None:
            out.status, out.step = "diverged", diff
            out.asked = calls[diff] if diff < len(calls) else None
            out.reason = (f"call {diff + 1} differs from the recording" if out.asked
                          else f"the recording has a call {diff + 1} the replay never made")
    return out
