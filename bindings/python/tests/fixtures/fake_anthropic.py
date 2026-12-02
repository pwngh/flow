"""A fake Anthropic Messages API for the gateway and recorder tests.

The answers are synthetic, in the event shapes Anthropic documents for
streamed Messages responses. ``FakeAnthropic`` is an ASGI app; ``serve`` runs
any ASGI app on a free local port in a background thread.

Each request is kept in ``seen`` (method, target, headers, body). ``script``
is a list of what to answer, one entry per request, consumed in order; when it
runs out the default streamed text answer is used. An entry is a dict:

- ``{"sse": [(event, data), ...], "hold": threading.Event}`` streams the
  events; with ``hold``, the last event waits until it is set.
- ``{"status": 529, "headers": [...], "body": b"..."}`` answers at once.
- ``{"sse": [...], "cut": True}`` ends the stream before the last event.
- ``{"sse": [...], "stall": threading.Event}`` sends nothing, not even the
  status line, until it is set.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import uvicorn


def text_answer(text="Synthetic answer.", model="claude-sonnet-4-5", msg_id="msg_synthetic_1"):
    return [
        ("message_start", {"type": "message_start", "message": {
            "id": msg_id, "type": "message", "role": "assistant", "model": model,
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 12, "output_tokens": 1}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "text", "text": ""}}),
        ("ping", {"type": "ping"}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": text[: len(text) // 2]}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": text[len(text) // 2:]}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": 6}}),
        ("message_stop", {"type": "message_stop"}),
    ]


def sse_bytes(event, data) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


class FakeAnthropic:
    def __init__(self, script=None):
        self.script = list(script or [])
        self.seen = []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "lifespan":
                while True:
                    m = await receive()
                    await send({"type": m["type"] + ".complete"})
                    if m["type"] == "lifespan.shutdown":
                        return
            return
        body = b""
        while True:
            m = await receive()
            body += m.get("body", b"")
            if not m.get("more_body"):
                break
        target = scope["raw_path"] + (b"?" + scope["query_string"] if scope["query_string"] else b"")
        self.seen.append({"method": scope["method"], "target": target.decode(),
                          "headers": list(scope["headers"]), "body": body})
        entry = self.script.pop(0) if self.script else {"sse": text_answer()}
        if entry.get("stall") is not None:
            while not entry["stall"].is_set():
                await asyncio.sleep(0.01)
        if "sse" not in entry:
            await send({"type": "http.response.start", "status": entry["status"],
                        "headers": entry.get("headers", [])})
            await send({"type": "http.response.body", "body": entry.get("body", b"")})
            return
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream"), (b"request-id", b"req_synthetic")]})
        events = entry["sse"]
        for i, (event, data) in enumerate(events):
            last = i == len(events) - 1
            if last and entry.get("cut"):
                return  # the connection ends without the final event
            if last and entry.get("hold") is not None:
                hold = entry["hold"]
                while not hold.is_set():
                    await asyncio.sleep(0.01)
            await send({"type": "http.response.body", "body": sse_bytes(event, data), "more_body": not last})


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Served:
    """An ASGI app running in a background thread on 127.0.0.1."""

    def __init__(self, app, port=None):
        self.port = port or free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning",
                                access_log=False, lifespan="on", server_header=False, date_header=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise RuntimeError("server did not start")
            time.sleep(0.01)
        return self

    def stop(self):
        self.server.should_exit = True
        self.thread.join(10)

    def __exit__(self, *exc):
        self.stop()


def serve(app, port=None) -> Served:
    return Served(app, port)
