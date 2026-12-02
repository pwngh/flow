"""The recorder socket protocol.

Processes in the path (the gateway, and the optional MCP proxy) send copies
of what passes through them to the recorder over a Unix stream socket,
``$FLOW_HOME/recorder.sock``. A sender never waits on the recorder: it queues
copies in a bounded buffer and drops what does not fit.

Each message is one line of canonical JSON (RFC 8785, so it holds no raw
newline) followed by ``size`` bytes of payload:

    {"type": "hello", "source": "gateway", "version": 1,
     "upstream": "https://api.anthropic.com", "size": 0}
    {"type": "event", "source": "gateway", "session": "<agent session id>",
     "file": "<12 hex>", "n": 3, "event_hmac": "<hex>", "chain_hmac": "<hex>",
     "body_size": 120, "size": 310}  + payload
    {"type": "seal", "source": "gateway", "session": "...", "file": "...",
     "count": 4, "last_hash": "<hex>", "size": 0}

An event's payload is its body followed by its metadata as canonical JSON
(``body_size`` says where the body ends). The keyed hash ``event_hmac`` is
taken over exactly these payload bytes, so the recorder can check it. The
body goes first because a streamed response's metadata (complete or not,
timings) is known only when the stream ends.

``session`` is the agent's own session id, as sent; ``file`` tells apart two
chains of the same session (a session that resumes after its idle seal
starts again at ``n`` 1 in a new file).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from . import jcs

VERSION = 1
SOCKET_NAME = "recorder.sock"


def socket_path(home: Path) -> Path:
    return Path(home) / SOCKET_NAME


def encode(header: dict, payload: bytes = b"") -> bytes:
    return jcs.canonical({**header, "size": len(payload)}) + b"\n" + payload


def event_payload(body: bytes, meta: dict) -> bytes:
    return body + jcs.canonical(meta)


def split_payload(payload: bytes, body_size: int) -> tuple[bytes, dict]:
    """Return (body, metadata) from an event payload."""
    return payload[:body_size], json.loads(payload[body_size:])


async def read_message(reader: asyncio.StreamReader) -> tuple[dict, bytes] | None:
    """Read one message. Returns None at a clean end of stream."""
    line = await reader.readline()
    if not line:
        return None
    if not line.endswith(b"\n"):
        raise asyncio.IncompleteReadError(line, None)
    header = json.loads(line)
    size = header.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ValueError("message has no valid size")
    payload = await reader.readexactly(size) if size else b""
    return header, payload
