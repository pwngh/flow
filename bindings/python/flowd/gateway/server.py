"""The model API gateway: forward every call, copy it to the recorder.

A raw ASGI app. Each request goes to the upstream unchanged and the answer
comes back as its bytes arrive. On the side, the gateway numbers each event
of an agent session, advances the session's keyed hash chain
(``flowd.session.chain``) and offers a copy to a bounded outbox that a
separate task sends to the recorder socket. A full outbox drops the copy;
the number and hash still advance, so the loss shows in the session file.
The gateway stores no credential and never waits on the recorder.
"""

from __future__ import annotations

import asyncio
import collections
import http.cookiejar
import logging
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx2

from ..session import chain, wire
from ..session.log import Template

log = logging.getLogger("flowd.gateway")

SESSION_HEADER = b"x-claude-code-session-id"
NO_SESSION = "none"

# Never forwarded as is: these describe one connection, not the message.
_HOP = {
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
    b"te", b"trailer", b"trailers", b"transfer-encoding", b"upgrade",
}
# Request headers kept in the copy. Credentials and cookies never are.
_RECORD_REQUEST = {
    b"anthropic-version", b"anthropic-beta", b"content-type", b"content-encoding",
    b"accept", b"user-agent", b"x-stainless-retry-count",
}
_RECORD_RESPONSE = {
    b"content-type", b"content-encoding", b"request-id", b"x-should-retry", b"retry-after",
}


def _forwardable(headers) -> list[tuple[bytes, bytes]]:
    """Drop hop-by-hop headers, including any the Connection header names."""
    named = set(_HOP)
    for name, value in headers:
        if name.lower() == b"connection":
            named.update(t.strip().lower() for t in value.split(b",") if t.strip())
    return [(n, v) for n, v in headers if n.lower() not in named]


def _recorded(headers, allowed) -> list[list[str]]:
    out = []
    for name, value in headers:
        name = name.lower()
        if name in allowed or (allowed is _RECORD_REQUEST and name.startswith(b"x-claude-code-")):
            out.append([name.decode("latin-1"), value.decode("latin-1")])
    return out


class Outbox:
    """A bounded queue of encoded messages, sent to the recorder socket."""

    def __init__(self, path: Path, limit: int, upstream: str | None = None):
        self.path = Path(path)
        self.upstream = upstream
        self.limit = limit
        self.size = 0
        self.dropped = 0
        self.connected = False
        self._items: collections.deque[bytes] = collections.deque()
        self._ready = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()

    def offer(self, message: bytes, *, seal: bool = False) -> bool:
        """Queue a copy, or drop it if the outbox is full. A seal may also use
        a reserve of 1/64 of the limit, so a session's end is not lost to the
        copies before it."""
        room = self.limit + (self.limit // 64 if seal else 0)
        if self.size + len(message) > room:
            self.dropped += 1
            log.warning(Template("recorder outbox full: dropped a %d-byte copy"), len(message))
            return False
        self._items.append(message)
        self.size += len(message)
        self._idle.clear()
        self._ready.set()
        return True

    async def run(self) -> None:
        hello = wire.encode({"type": "hello", "source": "gateway", "version": wire.VERSION,
                             "upstream": self.upstream})
        while True:
            try:
                _, writer = await asyncio.open_unix_connection(str(self.path))
            except OSError:
                await asyncio.sleep(1.0)
                continue
            self.connected = True
            try:
                writer.write(hello)
                await writer.drain()
                while True:
                    while not self._items:
                        self._idle.set()
                        self._ready.clear()
                        await self._ready.wait()
                    message = self._items.popleft()
                    self.size -= len(message)
                    # A message cut off by a broken connection is lost; the
                    # session's numbering shows it.
                    writer.write(message)
                    await writer.drain()
            except OSError:
                log.warning(Template("recorder connection lost"))
            finally:
                self.connected = False
                writer.close()
            await asyncio.sleep(1.0)

    async def drain(self, timeout: float) -> bool:
        """Wait until every queued copy is sent, if a recorder is there."""
        if not self.connected:
            return False
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False


@dataclass
class _Session:
    chain: chain.Chain
    file: str = field(default_factory=lambda: secrets.token_hex(6))
    last: float = field(default_factory=time.monotonic)
    inflight: int = 0


class Gateway:
    """The ASGI app. ``upstream`` is an origin, optionally with a path prefix."""

    def __init__(
        self,
        upstream: str,
        key: bytes,
        socket: Path,
        *,
        outbox_bytes: int = 64 << 20,
        idle_seal: float = 1800.0,
    ):
        parts = urlsplit(upstream)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"upstream {upstream!r} is not an http(s) URL")
        self.upstream = upstream.rstrip("/")
        self._host = parts.netloc.encode("latin-1")
        self._key = key
        self.outbox = Outbox(socket, outbox_bytes, f"{parts.scheme}://{parts.netloc}")
        self.idle_seal = idle_seal
        self.sessions: dict[str, _Session] = {}
        self._client: httpx2.AsyncClient | None = None
        self._tasks: list[asyncio.Task] = []

    # -- events ---------------------------------------------------------

    def _session(self, sid: str) -> _Session:
        s = self.sessions.get(sid)
        if s is None:
            s = self.sessions[sid] = _Session(chain.Chain(self._key))
        return s

    def _emit(self, sid: str, s: _Session, mac, body: bytes | None, body_size: int, meta: dict) -> int:
        """Finish an event's hash, number it, chain it, and offer a copy."""
        tail = wire.event_payload(b"", meta)
        mac.update(tail)
        e = mac.digest()
        n, h = s.chain.add(e)
        if body is not None:
            self.outbox.offer(wire.encode(
                {"type": "event", "source": "gateway", "session": sid, "file": s.file,
                 "n": n, "event_hmac": e.hex(), "chain_hmac": h.hex(), "body_size": body_size},
                body + tail,
            ))
        else:
            self.outbox.dropped += 1
            log.warning(Template("event %d too large for the recorder outbox: dropped"), n)
        return n

    def _seal(self, sid: str) -> None:
        s = self.sessions.pop(sid)
        self.outbox.offer(wire.encode(
            {"type": "seal", "source": "gateway", "session": sid, "file": s.file,
             "count": s.chain.count, "last_hash": s.chain.last.hex()},
        ), seal=True)

    def seal_all(self) -> None:
        for sid in list(self.sessions):
            self._seal(sid)

    async def _sealer(self) -> None:
        tick = min(30.0, max(0.05, self.idle_seal / 4))
        while True:
            await asyncio.sleep(tick)
            now = time.monotonic()
            for sid, s in list(self.sessions.items()):
                if s.inflight == 0 and now - s.last >= self.idle_seal:
                    self._seal(sid)

    # -- ASGI -----------------------------------------------------------

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
        elif scope["type"] == "http":
            await self._http(scope, receive, send)

    async def _lifespan(self, receive, send):
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                self._client = httpx2.AsyncClient(
                    trust_env=False,  # no .netrc credentials, no proxy settings
                    # Keep no cookie: Set-Cookie passes to the client untouched.
                    cookies=http.cookiejar.CookieJar(http.cookiejar.DefaultCookiePolicy(allowed_domains=[])),
                    timeout=httpx2.Timeout(connect=30.0, read=600.0, write=60.0, pool=30.0),
                )
                self._tasks = [asyncio.create_task(self.outbox.run()),
                               asyncio.create_task(self._sealer())]
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                # Streams the server cut are still writing their last event.
                deadline = time.monotonic() + 5.0
                while any(s.inflight for s in self.sessions.values()) and time.monotonic() < deadline:
                    await asyncio.sleep(0.01)
                self.seal_all()
                await self.outbox.drain(5.0)
                for task in self._tasks:
                    task.cancel()
                await self._client.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def _http(self, scope, receive, send):
        headers = scope["headers"]
        if any(name.lower() == b"origin" for name, _ in headers):
            await _plain(send, 403, b"flow gateway: requests from a browser are refused\n")
            return

        started = time.monotonic()
        chunks = []
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunks.append(message.get("body", b""))
            if not message.get("more_body"):
                break
        body = b"".join(chunks)

        sid = NO_SESSION
        for name, value in headers:
            if name.lower() == SESSION_HEADER:
                sid = value.decode("latin-1")
        s = self._session(sid)
        s.last = started  # the idle clock counts from the last request
        s.inflight += 1
        try:
            await self._forward(scope, receive, send, headers, body, sid, s, started)
        finally:
            s.inflight -= 1

    async def _forward(self, scope, receive, send, headers, body, sid, s, started):
        target = scope.get("raw_path") or scope["path"].encode("latin-1")
        if scope.get("query_string"):
            target += b"?" + scope["query_string"]
        path = target.decode("latin-1")

        mac = chain.event_mac(self._key)
        mac.update(body)
        request_n = self._emit(sid, s, mac, self._fits(body), len(body), {
            "kind": "request", "method": scope["method"], "path": path,
            "headers": _recorded(headers, _RECORD_REQUEST), "at_ms": int(time.time() * 1000),
        })

        # Exactly the client's headers, none of the HTTP library's defaults;
        # the length is the body's own.
        out = [(b"host", self._host)]
        out += [(n, v) for n, v in _forwardable(headers) if n.lower() not in (b"host", b"content-length")]
        if body:
            out.append((b"content-length", str(len(body)).encode()))
        else:
            out += [(n, v) for n, v in _forwardable(headers) if n.lower() == b"content-length"]
        request = self._client.build_request(scope["method"], self.upstream + path, content=body)
        request.headers = httpx2.Headers(out)

        answer = _Answer(chain.event_mac(self._key))
        pump = asyncio.create_task(self._pump(request, send, answer))
        watcher = asyncio.create_task(_wait_disconnect(receive))
        try:
            done, _ = await asyncio.wait({pump, watcher}, return_when=asyncio.FIRST_COMPLETED)
            if pump not in done:
                # The client left: stop waiting on the upstream at once.
                answer.error = answer.error or "client disconnected"
        finally:
            watcher.cancel()
            if not pump.done():
                pump.cancel()
                answer.error = answer.error or "gateway stopped"
            # Let the pump close the upstream response before the event is final.
            await asyncio.gather(pump, return_exceptions=True)
            meta = {
                "kind": "response", "request_n": request_n, "status": answer.status,
                "headers": _recorded(answer.headers, _RECORD_RESPONSE),
                "complete": answer.complete,
                "first_byte_ms": None if answer.first_byte is None else round((answer.first_byte - started) * 1000),
                "total_ms": round((time.monotonic() - started) * 1000),
            }
            if answer.error:
                meta["error"] = answer.error
            kept = None if answer.kept is None else bytes(answer.kept)
            self._emit(sid, s, answer.mac, kept, 0 if kept is None else len(kept), meta)

    async def _pump(self, request, send, answer: "_Answer") -> None:
        try:
            response = await self._client.send(request, stream=True)
        except httpx2.HTTPError as exc:
            answer.error = f"upstream unreachable: {type(exc).__name__}"
            payload = b'{"type":"error","error":{"type":"api_error","message":"flow gateway: upstream unreachable"}}'
            answer.add(payload, self.outbox.limit)
            answer.headers = [(b"content-type", b"application/json")]
            await _plain(send, 502, payload, b"application/json")
            return
        try:
            answer.status = response.status_code
            answer.headers = _forwardable(response.headers.raw)
            await send({"type": "http.response.start", "status": answer.status, "headers": answer.headers})
            async for chunk in response.aiter_raw():
                if answer.first_byte is None:
                    answer.first_byte = time.monotonic()
                answer.add(chunk, self.outbox.limit)
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            answer.complete = True
        except httpx2.HTTPError as exc:
            answer.error = f"upstream stream failed: {type(exc).__name__}"
        except OSError:
            answer.error = "client disconnected"
        finally:
            await response.aclose()

    def _fits(self, body: bytes) -> bytes | None:
        return body if len(body) <= self.outbox.limit else None


class _Answer:
    """What came back for one request, filled in as it streams."""

    def __init__(self, mac):
        self.mac = mac
        self.status = 502
        self.headers: list = []
        self.complete = False
        self.first_byte: float | None = None
        self.error: str | None = None
        self.kept: bytearray | None = bytearray()

    def add(self, chunk: bytes, limit: int) -> None:
        self.mac.update(chunk)
        if self.kept is not None:
            self.kept += chunk
            if len(self.kept) > limit:
                self.kept = None  # too large to copy; still hashed


async def _wait_disconnect(receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


async def _plain(send, status: int, body: bytes, ctype: bytes = b"text/plain; charset=utf-8") -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", ctype), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def run(port: int, upstream: str) -> int:
    """``flow gateway``: serve on 127.0.0.1 until SIGTERM or SIGINT, then seal."""
    import os

    import uvicorn

    import sys

    from ..session.home import PrivacyError, check_private, flow_home, install_key
    from ..session.log import setup

    os.umask(0o077)
    setup()  # every log line, uvicorn's too, goes through the payload filter
    home = flow_home()
    try:
        check_private(home)
    except PrivacyError as exc:
        print(f"flow gateway: {exc}", file=sys.stderr)
        return 2
    app = Gateway(upstream, install_key(home), wire.socket_path(home))
    # On SIGTERM, streams still open after 10 s are cut, recorded as
    # incomplete, and then every session is sealed.
    config = uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="on", log_level="warning",
                            log_config=None, access_log=False, server_header=False, date_header=False,
                            timeout_graceful_shutdown=10)
    server = uvicorn.Server(config)
    server.run()
    return 0 if server.started else 1
