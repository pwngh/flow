"""Synthetic recorded sessions: what the gateway would send the recorder.

``Sim`` plays the gateway's part (numbering, keyed hash chain, the wire
payloads) and feeds a real ``Recorder``, so a test gets a real session file
to read back. The data is synthetic.
"""

from __future__ import annotations

import json

from flowd.session import chain, read_session, wire
from flowd.session.chains import derive
from flowd.session.recorder import Recorder

KEY = bytes(range(32))
MODEL = "claude-sonnet-4-5"
TOOLS = [{"name": "lookup_employee", "description": "Look up an employee record by id.",
          "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}]


def user(text):
    return {"role": "user", "content": text}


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
    b = {"model": MODEL, "max_tokens": 1024, "stream": True, "system": "You are a synthetic HR assistant.",
         "tools": TOOLS, "messages": messages}
    b.update(over)
    return b


def sse(blocks, stop_reason="end_turn", usage=None, model=MODEL, cut=False):
    """A Messages stream for an answer with these content blocks. Text arrives
    in two deltas and tool input as partial JSON in pieces."""
    usage = usage or {"input_tokens": 40, "output_tokens": 1, "cache_read_input_tokens": 0}
    events = [{"type": "message_start", "message": {"id": "msg_syn", "type": "message", "role": "assistant",
                                                     "model": model, "content": [], "stop_reason": None,
                                                     "stop_sequence": None, "usage": dict(usage)}}]
    for i, block in enumerate(blocks):
        if block["type"] == "text":
            events.append({"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}})
            t = block["text"]
            for part in (t[: len(t) // 2], t[len(t) // 2:]):
                events.append({"type": "content_block_delta", "index": i,
                               "delta": {"type": "text_delta", "text": part}})
        else:
            start = {k: v for k, v in block.items() if k != "input"}
            start["input"] = {}
            events.append({"type": "content_block_start", "index": i, "content_block": start})
            raw = json.dumps(block["input"])
            for j in range(0, len(raw), 5):
                events.append({"type": "content_block_delta", "index": i,
                               "delta": {"type": "input_json_delta", "partial_json": raw[j:j + 5]}})
        events.append({"type": "content_block_stop", "index": i})
    events.append({"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                   "usage": {"output_tokens": 17}})
    events.append({"type": "message_stop"})
    if cut:
        events = events[:-2]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


class Sim:
    def __init__(self, home, session="sess-1"):
        self.home = home
        self.recorder = Recorder(home, KEY)
        self.session = session
        self.file = "a1b2c3d4e5f6"
        self.chain = chain.Chain(KEY)
        self.upstream = "https://api.anthropic.com"

    def _send(self, body_bytes: bytes, meta: dict) -> int:
        payload = wire.event_payload(body_bytes, meta)
        e = chain.event_hash(KEY, payload)
        n, h = self.chain.add(e)
        self.recorder.handle({"type": "event", "session": self.session, "file": self.file, "n": n,
                              "event_hmac": e.hex(), "chain_hmac": h.hex(), "body_size": len(body_bytes)},
                             payload, self.upstream)
        return n

    def lose(self) -> int:
        """An event the gateway numbered but could not queue."""
        n, _ = self.chain.add(chain.event_hash(KEY, b"lost"))
        return n

    def call(self, request: dict, answer: bytes | None = None, *, status=200, headers=(), path="/v1/messages?beta=true",
             request_class="main", content_type="text/event-stream", complete=True, raw_request=None):
        req_headers = [["content-type", "application/json"], ["x-claude-code-session-id", self.session],
                       ["x-claude-code-prompt-id", "prompt-1"], ["x-claude-code-request-class", request_class],
                       *[list(h) for h in headers]]
        raw = raw_request if raw_request is not None else json.dumps(request).encode()
        n = self._send(raw, {"kind": "request", "method": "POST", "path": path,
                             "headers": req_headers, "at_ms": 0})
        if answer is None:
            answer = sse([text("Synthetic answer.")])
        self._send(answer, {"kind": "response", "request_n": n, "status": status,
                            "headers": [["content-type", content_type]], "complete": complete,
                            "first_byte_ms": 5, "total_ms": 9})
        return n

    def seal(self):
        self.recorder.handle({"type": "seal", "session": self.session, "file": self.file,
                              "count": self.chain.count, "last_hash": self.chain.last.hex()}, b"", None)

    def path(self):
        (p,) = list((self.home / "sessions").rglob("*.jsonl"))
        return p

    def read(self):
        return read_session(self.path(), KEY)

    def derive(self):
        return derive(self.read())
