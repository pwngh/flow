"""The proxy's view-only record.

Each proxy run becomes one file,
``FLOW_HOME/proxy/<yyyy>/<mm>/<dd>/<server>-<12 hex>.jsonl`` (the ``file`` the
proxy sent), JSON Lines:

- ``{"t": "header", "format": "flow-proxy", "version": 1, "server",
  "protocol": "2025-11-25", "agent_session", "started_ms"}``
- ``{"t": "tools", "n", "tools": [{"name", "description", "inputSchema",
  "outputSchema", "hints"}]}`` for each ``tools/list`` reply. ``hints`` holds
  the four MCP hints exactly as the server gave them: a hint the server left
  out is left out here too.
- ``{"t": "call", "n", "id", "name", "arguments", "result" | "error", "ms"}``
  for each ``tools/call``, written when its reply arrives.
- ``{"t": "gap", "from", "to"}`` for copies the proxy could not deliver.
- ``{"t": "end", "count", "complete", "exit", "counts"}``: ``counts`` has one
  entry per method and per kind of message, everything else included.

MCP request IDs cannot be joined to a model's ``tool_use`` IDs reliably, so
this record is never merged into a session and never used by the release
gate. Values matching known credential shapes are redacted before writing.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import socketserver
import stat
import time
from collections import Counter

from pathlib import Path

from ..redactors import secret_redactor
from ..session.home import ensure_dir, flow_home
from .stdio import socket_path

PROTOCOL = "2025-11-25"
HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")


def _tool_view(tool: dict) -> dict:
    annotations = tool.get("annotations") or {}
    view = {
        "name": tool.get("name"),
        "description": tool.get("description"),
        "inputSchema": tool.get("inputSchema"),
        "hints": {h: annotations[h] for h in HINTS if h in annotations},
    }
    if "outputSchema" in tool:
        view["outputSchema"] = tool["outputSchema"]
    return view


class ProxyRecord:
    """Turns one connection's copies into one record file."""

    def __init__(self, hello: dict, home: str | None = None, redact=None):
        home = home or str(flow_home())
        started = time.time_ns() // 1_000_000
        day = time.strftime("%Y/%m/%d", time.gmtime(started / 1000))
        folder = os.path.join(home, "proxy", day)
        ensure_dir(Path(folder))
        server = "".join(c if c.isalnum() or c in "-_." else "_" for c in str(hello.get("server", "")))
        file_id = str(hello.get("file", ""))
        if len(file_id) != 12 or any(c not in "0123456789abcdef" for c in file_id):
            file_id = secrets.token_hex(6)
        self.path = os.path.join(folder, f"{server or 'server'}-{file_id}.jsonl")
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600)
        self._file = os.fdopen(fd, "wb")
        self._redact = secret_redactor()
        self._redact_json = redact  # the recorder's redaction rules, if given
        self._last_n = 0
        self._pending: dict = {}
        self.counts: Counter = Counter()
        self._write({
            "t": "header", "format": "flow-proxy", "version": 1,
            "server": hello.get("server"), "protocol": PROTOCOL,
            "agent_session": hello.get("agent_session"), "started_ms": started,
        })

    def _write(self, record: dict) -> None:
        if self._redact_json is not None:
            record = self._redact_json(record)
        data = json.dumps(record, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self._file.write((self._redact(data) or data) + b"\n")

    def message(self, frame: dict, line: bytes) -> None:
        n = frame.get("n", 0)
        if n > self._last_n + 1:
            self._write({"t": "gap", "from": self._last_n + 1, "to": n - 1})
        self._last_n = max(self._last_n, n)
        try:
            msg = json.loads(line)
        except ValueError:
            self.counts["unparsed"] += 1
            return
        if not isinstance(msg, dict):
            self.counts["unparsed"] += 1
            return
        direction = frame.get("dir")
        method = msg.get("method")
        if "method" in msg:
            if not isinstance(method, str):
                self.counts["unparsed"] += 1
                return
            if method == "notifications/cancelled":
                params = msg.get("params")
                if not isinstance(params, dict):
                    self.counts["unparsed"] += 1
                    return
                if direction == "to_server":
                    self._pending.pop(_key(params.get("requestId")), None)
            elif (direction == "to_server" and method in ("tools/list", "tools/call")
                    and "id" in msg):
                self._pending[_key(msg["id"])] = (msg, frame.get("ms"))
            self.counts[method] += 1
            return
        if "id" not in msg:
            self.counts["unparsed"] += 1
            return
        self.counts["response"] += 1
        if direction != "to_client":
            return
        request, sent_ms = self._pending.pop(_key(msg["id"]), (None, None))
        if request is None:
            return
        if request["method"] == "tools/list" and isinstance(msg.get("result"), dict):
            tools = msg["result"].get("tools")
            if not isinstance(tools, list):
                return  # counted as a response; nothing to record
            self._write({"t": "tools", "n": n,
                         "tools": [_tool_view(t) for t in tools if isinstance(t, dict)]})
        elif request["method"] == "tools/call":
            params = request.get("params") or {}
            call = {"t": "call", "n": n, "id": msg["id"], "name": params.get("name"),
                    "arguments": params.get("arguments")}
            if "error" in msg:
                call["error"] = msg["error"]
            else:
                call["result"] = msg.get("result")
            if sent_ms is not None and frame.get("ms") is not None:
                call["ms"] = frame["ms"] - sent_ms
            self._write(call)

    def close(self, seal: dict | None = None) -> None:
        count = seal.get("count", self._last_n) if seal else self._last_n
        if count > self._last_n:
            self._write({"t": "gap", "from": self._last_n + 1, "to": count})
        self._write({"t": "end", "count": count, "complete": seal is not None,
                     "exit": seal.get("exit") if seal else None,
                     "counts": dict(sorted(self.counts.items()))})
        self._file.flush()
        os.fsync(self._file.fileno())
        self._file.close()


def _key(request_id):
    return json.dumps(request_id)


def _read_message(rfile):
    """One recorder-socket message (``flowd.session.wire``), or None at the end."""
    line = rfile.readline()
    if not line.endswith(b"\n"):
        return None
    header = json.loads(line)
    size = header.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ValueError("message has no valid size")
    payload = rfile.read(size) if size else b""
    if len(payload) != size:
        return None
    return header, payload


class _Handler(socketserver.StreamRequestHandler):
    """Takes the messages whose source is the proxy; the M1 recorder will
    hand those to ProxyRecord the same way."""

    def handle(self):
        record = None
        seal = None
        try:
            while (message := _read_message(self.rfile)) is not None:
                header, payload = message
                if header.get("source") != "proxy":
                    continue
                kind = header.get("type")
                if kind == "hello" and record is None:
                    record = ProxyRecord(header, self.server.home)
                elif kind == "event" and record is not None:
                    try:
                        record.message(header, payload)
                    except (AttributeError, TypeError, ValueError):
                        record.counts["unparsed"] += 1  # malformed fields
                elif kind == "seal":
                    seal = header
                    break
        except ValueError:
            pass  # a broken message ends the connection; the record says so
        finally:
            if record is not None:
                record.close(seal)


def _clear_stale_socket(path: str) -> None:
    """Remove a socket left by a recorder that is gone; refuse anything else."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(mode):
        raise FileExistsError(f"{path} exists and is not a socket")
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.connect(path)
    except ConnectionRefusedError:
        os.unlink(path)
        return
    finally:
        probe.close()
    raise FileExistsError(f"a recorder already listens on {path}")


class RecordServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: str, home: str | None = None):
        self.home = home or str(flow_home())
        ensure_dir(Path(os.path.dirname(path) or "."))
        _clear_stale_socket(path)
        old = os.umask(0o177)
        try:
            super().__init__(path, _Handler)
        finally:
            os.umask(old)


def main() -> int:
    os.umask(0o077)
    path = socket_path()
    with RecordServer(path) as server:
        print(f"flowd.proxy.record: listening on {path}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            os.unlink(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
