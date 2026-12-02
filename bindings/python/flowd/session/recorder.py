"""The recorder: copies from the gateway in, session files out.

``flow recorder`` listens on ``$FLOW_HOME/recorder.sock`` (``wire``). Each
event copy is checked against its keyed hash, turned into the stored content
(the request body as JSON; the response's answer assembled from its stream),
and appended to its session's file. A seal closes the file. The recorder is a
separate process: when it is slow or down, the gateway drops copies and the
session's numbering shows the loss.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .. import __version__
from . import anthropic, chain, redact, retention, wire
from .chains import RULE_VERSION
from .home import check_private, ensure_dir, install_key, load_config
from .log import Safe, Template
from .writer import SessionWriter, session_path

log = logging.getLogger("flowd.recorder")

# Files with no message for this long are closed, unsealed (the gateway died).
IDLE_CLOSE = 3600.0


def _header(headers, name: str):
    for n, v in headers:
        if n == name:
            return v
    return None


def _body(body: bytes):
    """A request body as JSON if it is JSON, else as base64."""
    try:
        return {"json": json.loads(body)} if body else {"json": None}
    except ValueError:
        return {"base64": base64.b64encode(body).decode("ascii")}


def request_content(meta: dict, body: bytes) -> dict:
    return {
        "method": meta.get("method"),
        "path": meta.get("path"),
        "headers": meta.get("headers", []),
        "at_ms": meta.get("at_ms"),
        "body": _body(body),
    }


def response_content(meta: dict, body: bytes) -> dict:
    headers = meta.get("headers", [])
    answer = anthropic.assemble(meta.get("status", 0), body, _header(headers, "content-type"),
                                _header(headers, "content-encoding"))
    content = {
        "request_n": meta.get("request_n"),
        "status": meta.get("status"),
        "headers": headers,
        "complete": meta.get("complete"),  # the bytes all arrived
        "ok": answer["ok"],  # and they hold a whole answer
        "message": answer.get("message"),
        "first_byte_ms": meta.get("first_byte_ms"),
        "total_ms": meta.get("total_ms"),
    }
    if "json" in answer:
        content["json"] = answer["json"]
    for key in ("error", "problems", "stopped", "events"):
        if answer.get(key):
            content[key] = answer[key]
    if meta.get("error"):
        content["transport_error"] = meta["error"]
    return content


class _File:
    def __init__(self, writer: SessionWriter):
        self.writer = writer
        self.expect = 1  # the next number the gateway will send
        self.ids: dict[int, tuple] = {}  # request n -> (prompt_id, request_class, agent_id)
        self.last = time.monotonic()


class Recorder:
    def __init__(self, home: Path, key: bytes, redactor: redact.Redactor | None = None):
        self.home = Path(home)
        self.key = key
        self.redactor = redactor or redact.Redactor(key)
        self.files: dict[tuple[str, str], _File] = {}

    # Messages are handled one at a time on one event loop, in arrival order.
    def handle(self, header: dict, payload: bytes, upstream: str | None) -> None:
        kind = header.get("type")
        if kind == "event":
            self._event(header, payload, upstream)
        elif kind == "seal":
            f = self._file(header, upstream, first=None)
            if header["count"] >= f.expect:
                f.writer.gap({"reason": "copies were lost before reaching the recorder",
                              "from": f.expect, "to": header["count"]})
            f.writer.seal(header["count"], header["last_hash"])
            del self.files[(header["session"], header["file"])]

    def _file(self, header: dict, upstream: str | None, first: int | None) -> _File:
        key = (header["session"], header["file"])
        f = self.files.get(key)
        if f is None:
            path = session_path(self.home, header["session"])
            f = self.files[key] = _File(SessionWriter(path, {
                "agent": {"name": "claude-code", "session_id": header["session"]},
                "api": "anthropic-messages",
                "upstream": upstream,
                "data": "synthetic",
                "redaction": {"policy": redact.POLICY, "version": redact.VERSION},
                "chain_rule_version": RULE_VERSION,
                "recorder_version": __version__,
                "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            }))
            if first != 1:
                f.writer.gap({"reason": "the recorder started after this session did"})
                f.expect = first or 1
        f.last = time.monotonic()
        return f

    def _event(self, header: dict, payload: bytes, upstream: str | None) -> None:
        n = header["n"]
        f = self._file(header, upstream, first=n)
        if n != f.expect:
            f.writer.gap({"reason": "copies were lost before reaching the recorder", "from": f.expect, "to": n - 1})
        f.expect = n + 1
        if not hmac.compare_digest(chain.event_hash(self.key, payload), bytes.fromhex(header["event_hmac"])):
            f.writer.gap({"reason": "a copy failed its hash check", "n": n})
            return
        body, meta = wire.split_payload(payload, header["body_size"])
        if meta.get("kind") == "request":
            content = request_content(meta, body)
        else:
            content = response_content(meta, body)
        del body
        # Redaction happens here, before the writer or a log sees the content.
        content, changed = self.redactor.event(meta.get("kind"), content)
        if meta.get("kind") == "request":
            headers = content["headers"]
            ids = tuple(_header(headers, f"x-claude-code-{k}") for k in ("prompt-id", "request-class", "agent-id"))
            f.ids[n] = ids
        else:
            ids = f.ids.pop(meta.get("request_n"), (None, None, None))
        f.writer.event({
            "n": n,
            "event_hmac": header["event_hmac"],
            "chain_hmac": header["chain_hmac"],
            "kind": meta.get("kind"),
            "prompt_id": ids[0],
            "request_class": ids[1],
            "agent_id": ids[2],
            "content": content,
            "redacted": changed,
        })

    def close_idle(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        for key, f in list(self.files.items()):
            if now - f.last >= IDLE_CLOSE:
                f.writer.close()
                del self.files[key]

    def close_all(self) -> None:
        for f in self.files.values():
            f.writer.close()
        self.files.clear()

    async def connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream = None
        proxy = None  # a stdio MCP proxy's run: its own view-only record
        seal = None
        try:
            while (message := await wire.read_message(reader)) is not None:
                header, payload = message
                if header.get("type") == "hello":
                    if header.get("source") == "proxy" and proxy is None:
                        from ..proxy.record import ProxyRecord

                        proxy = ProxyRecord(header, str(self.home), redact=self.redactor.json)
                    parts = urlsplit(header.get("upstream") or "")
                    upstream = f"{parts.scheme}://{parts.netloc}" if parts.netloc else None
                    continue
                try:
                    if proxy is not None:
                        if header.get("type") == "seal":
                            seal = header
                            break
                        proxy.message(header, payload)
                    else:
                        self.handle(header, payload, upstream)
                except (AttributeError, KeyError, TypeError, ValueError) as exc:
                    log.warning(Template("a malformed message was skipped (%s)"), Safe(type(exc).__name__))
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            log.warning(Template("a sender connection ended mid-message"))
        finally:
            if proxy is not None:
                proxy.close(seal)
            writer.close()


async def serve(home: Path, key: bytes, ready: asyncio.Event | None = None, *,
                redactor: redact.Redactor | None = None, retention_days: int = retention.DEFAULT_DAYS) -> None:
    recorder = Recorder(home, key, redactor)
    retention.apply(home, retention_days)
    path = wire.socket_path(home)
    try:
        path.unlink()  # a socket left by a recorder that stopped
    except FileNotFoundError:
        pass
    server = await asyncio.start_unix_server(recorder.connection, str(path))
    os.chmod(path, 0o600)
    if ready is not None:
        ready.set()
    try:
        async with server:
            ticks = 0
            while True:
                await asyncio.sleep(60)
                recorder.close_idle()
                ticks += 1
                if ticks % (24 * 60) == 0:  # once a day
                    open_paths = [f.writer.path for f in recorder.files.values()]
                    retention.apply(home, retention_days, keep=open_paths)
    finally:
        recorder.close_all()


def run() -> int:
    """``flow recorder``: write session files until SIGTERM or SIGINT."""
    import signal

    from .home import flow_home

    from .home import PrivacyError
    from .log import setup

    os.umask(0o077)
    setup()
    home = flow_home()
    try:
        check_private(home)
        config = load_config(home)
    except PrivacyError as exc:
        print(f"flow recorder: {exc}", file=sys.stderr)
        return 2
    home = ensure_dir(home)
    key = install_key(home)
    rules = config["redact"]
    redactor = redact.Redactor(key, patterns=rules.get("patterns", ()), keys=rules.get("keys", ()))

    async def main():
        task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, task.cancel)
        try:
            await serve(home, key, redactor=redactor, retention_days=config["retention_days"])
        except asyncio.CancelledError:
            pass

    asyncio.run(main())
    return 0
