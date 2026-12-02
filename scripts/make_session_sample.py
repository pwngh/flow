"""Write the playground's synthetic session sample and what the reader makes of it.

    cd bindings/python && PYTHONPATH=. python ../../scripts/make_session_sample.py

Plays the gateway's part for one synthetic Claude Code session of an HR, Jira
and Slack assistant, feeds the real recorder (``flowd.session.recorder``), and
writes:

- ``web/samples/hr-assistant.session.jsonl``: the session file, sealed with
  the synthetic key below, and ``web/samples/hr-assistant.key``, that key in
  hex, so the page can check the hash chain.
- ``conformance/sessions/hr-assistant.expected.json``: what Python's reader
  and chain derivation report for it. The playground's ``web/lib/session.js``
  must report the same (``web/verify.js``).

Every name, prompt and tool result is made up. Run from ``bindings/python``
so ``flowd`` imports from source (no native build needed).
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from flowd.session import chain, read_session, wire
from flowd.session.chains import derive
from flowd.session.recorder import Recorder

ROOT = Path(__file__).resolve().parent.parent
KEY = bytes(range(32))  # synthetic: published with the sample so the page can check the chain
MODEL = "claude-sonnet-4-5"
SESSION = "hr-assistant-sample"
SYSTEM = "You are a synthetic internal assistant for HR, Jira and Slack. All data is made up."
TOOLS = [
    {"name": "lookup_employee", "description": "Look up an employee record by id.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
    {"name": "create_jira_issue", "description": "Create a Jira issue in a project.",
     "input_schema": {"type": "object", "properties": {"project": {"type": "string"}, "summary": {"type": "string"}},
                      "required": ["project", "summary"]}},
    {"name": "post_slack_message", "description": "Post a message to a Slack channel.",
     "input_schema": {"type": "object", "properties": {"channel": {"type": "string"}, "text": {"type": "string"}},
                      "required": ["channel", "text"]}},
]


def text(t):
    return {"type": "text", "text": t}


def tool_use(id_, name, input_):
    return {"type": "tool_use", "id": id_, "name": name, "input": input_}


def tool_result(id_, content, is_error=False):
    out = {"type": "tool_result", "tool_use_id": id_, "content": content}
    if is_error:
        out["is_error"] = True
    return out


def body(messages, **over):
    b = {"model": MODEL, "max_tokens": 1024, "stream": True, "system": SYSTEM, "tools": TOOLS,
         "messages": messages}
    b.update(over)
    return b


def sse(blocks, stop_reason, usage):
    events = [{"type": "message_start", "message": {"id": "msg_synthetic", "type": "message", "role": "assistant",
                                                     "model": MODEL, "content": [], "stop_reason": None,
                                                     "stop_sequence": None, "usage": usage}}]
    for i, block in enumerate(blocks):
        if block["type"] == "text":
            events.append({"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}})
            events.append({"type": "content_block_delta", "index": i,
                           "delta": {"type": "text_delta", "text": block["text"]}})
        else:
            events.append({"type": "content_block_start", "index": i,
                           "content_block": {**{k: v for k, v in block.items() if k != "input"}, "input": {}}})
            events.append({"type": "content_block_delta", "index": i,
                           "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}})
        events.append({"type": "content_block_stop", "index": i})
    events.append({"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                   "usage": {"output_tokens": 40 + 10 * len(blocks)}})
    events.append({"type": "message_stop"})
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


class Gateway:
    """Numbers and hashes events as the gateway does, and hands them to the recorder."""

    def __init__(self, home: Path):
        self.recorder = Recorder(home, KEY)
        self.chain = chain.Chain(KEY)

    def _send(self, raw: bytes, meta: dict) -> int:
        payload = wire.event_payload(raw, meta)
        e = chain.event_hash(KEY, payload)
        n, h = self.chain.add(e)
        self.recorder.handle({"type": "event", "session": SESSION, "file": "000000000001", "n": n,
                              "event_hmac": e.hex(), "chain_hmac": h.hex(), "body_size": len(raw)},
                             payload, "https://api.anthropic.com")
        return n

    def call(self, request, blocks, stop_reason, usage, prompt_id, request_class="main",
             path="/v1/messages?beta=true", content_type="text/event-stream"):
        headers = [["content-type", "application/json"], ["x-claude-code-session-id", SESSION],
                   ["x-claude-code-prompt-id", prompt_id], ["x-claude-code-request-class", request_class]]
        n = self._send(json.dumps(request).encode(), {"kind": "request", "method": "POST", "path": path,
                                                      "headers": headers, "at_ms": 0})
        answer = sse(blocks, stop_reason, usage) if blocks is not None else json.dumps(usage).encode()
        self._send(answer, {"kind": "response", "request_n": n, "status": 200,
                            "headers": [["content-type", content_type]], "complete": True,
                            "first_byte_ms": 180, "total_ms": 900})
        return n

    def seal(self):
        self.recorder.handle({"type": "seal", "session": SESSION, "file": "000000000001",
                              "count": self.chain.count, "last_hash": self.chain.last.hex()}, b"", None)


def record(home: Path) -> Path:
    g = Gateway(home)
    u = lambda i, o: {"input_tokens": i, "output_tokens": o, "cache_read_input_tokens": 0}  # noqa: E731

    # Chain 1, eligible: look up an employee, open a Jira issue, tell Slack.
    ask = {"role": "user", "content": "Dana (E-1042) needs a new laptop. Open an IT ticket and tell #it-help."}
    m = [ask]
    a1 = [text("Let me look up the employee first."), tool_use("toolu_01", "lookup_employee", {"id": "E-1042"})]
    g.call(body(m), a1, "tool_use", u(420, 1), "prompt-1")
    m = m + [{"role": "assistant", "content": a1},
             {"role": "user", "content": [tool_result("toolu_01", '{"name": "Dana Example", "team": "Design"}')]}]
    a2 = [tool_use("toolu_02", "create_jira_issue", {"project": "IT", "summary": "New laptop for Dana Example"})]
    g.call(body(m), a2, "tool_use", u(510, 1), "prompt-1")
    m = m + [{"role": "assistant", "content": a2},
             {"role": "user", "content": [tool_result("toolu_02", '{"key": "IT-7"}')]}]
    a3 = [tool_use("toolu_03", "post_slack_message", {"channel": "#it-help", "text": "IT-7: new laptop for Dana"})]
    g.call(body(m), a3, "tool_use", u(580, 1), "prompt-1")
    m = m + [{"role": "assistant", "content": a3},
             {"role": "user", "content": [tool_result("toolu_03", "channel_not_found", is_error=True)]}]
    a4 = [text("I opened IT-7. Posting to #it-help failed: the channel was not found.")]
    g.call(body(m), a4, "end_turn", u(640, 1), "prompt-1")

    # A side request: a token count, never joined to a chain.
    g.call({"model": MODEL, "messages": [ask]}, None, None, {"input_tokens": 120}, "prompt-1",
           path="/v1/messages/count_tokens?beta=true", content_type="application/json")

    # Chain 2, ineligible: the client added text beside the tool result.
    ask2 = {"role": "user", "content": "How many vacation days does E-2001 have left?"}
    m = [ask2]
    b1 = [tool_use("toolu_04", "lookup_employee", {"id": "E-2001"})]
    g.call(body(m), b1, "tool_use", u(400, 1), "prompt-2")
    m = m + [{"role": "assistant", "content": b1},
             {"role": "user", "content": [tool_result("toolu_04", '{"name": "Sam Example", "vacation_days": 12}'),
                                          text("<reminder>Be brief.</reminder>")]}]
    b2 = [text("Sam Example has 12 vacation days left.")]
    g.call(body(m), b2, "end_turn", u(470, 1), "prompt-2")

    g.seal()
    (path,) = list((home / "sessions").rglob("*.jsonl"))
    return path


def expected(path: Path) -> dict:
    session = read_session(path, KEY)
    derived = derive(session)
    return {
        "key_hex": KEY.hex(),
        "status": session.status,
        "reasons": session.reasons,
        "events": len(session.events),
        "side": derived.side,
        "chains": [{
            "first_n": c.first_n, "prompt_id": c.prompt_id, "request_class": c.request_class,
            "model": c.model, "status": c.status, "reasons": c.reasons,
            "rounds": [{"request_n": r.request_n, "response_n": r.response_n, "ok": r.ok, "attempts": r.attempts}
                       for r in c.rounds],
            "tool_calls": [{"id": t.id, "name": t.name, "input": t.input, "round": t.round,
                            "answered": t.answered, "result": t.result, "is_error": t.is_error}
                           for t in c.tool_calls],
        } for c in derived.chains],
    }


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        path = record(Path(tmp))
        out = expected(path)
        sample = ROOT / "web/samples/hr-assistant.session.jsonl"
        sample.parent.mkdir(parents=True, exist_ok=True)
        sample.write_bytes(path.read_bytes())
        (sample.parent / "hr-assistant.key").write_text(KEY.hex() + "\n")
    exp = ROOT / "conformance/sessions/hr-assistant.expected.json"
    exp.parent.mkdir(parents=True, exist_ok=True)
    exp.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(f"wrote {sample.relative_to(ROOT)} and {exp.relative_to(ROOT)}: {out['status']}, "
          f"{len(out['chains'])} chains, side {out['side']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
