"""The gateway forwards every call unchanged and streams answers as they come."""

import gzip
import json
import sys
import threading
from pathlib import Path

import pytest

httpx2 = pytest.importorskip("httpx2")
pytest.importorskip("uvicorn")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from collector import Collector, short_socket_dir  # noqa: E402
from fake_anthropic import FakeAnthropic, sse_bytes, serve, text_answer  # noqa: E402

from flowd.gateway.server import Gateway  # noqa: E402

KEY = bytes(range(32))
BODY = json.dumps({"model": "claude-sonnet-4-5", "max_tokens": 64, "stream": True,
                   "messages": [{"role": "user", "content": "Synthetic question."}]}).encode()
HEADERS = [
    ("authorization", "Bearer synthetic-token"),
    ("anthropic-version", "2023-06-01"),
    ("anthropic-beta", "beta-one"),
    ("anthropic-beta", "beta-two"),
    ("content-type", "application/json"),
    ("x-claude-code-session-id", "sess-1"),
    ("x-claude-code-prompt-id", "prompt-1"),
    ("x-claude-code-request-class", "main"),
]


@pytest.fixture
def sock():
    return short_socket_dir() / "recorder.sock"


def _gateway(upstream, sock, **kw):
    return serve(Gateway(upstream.url, KEY, sock, **kw))


def test_stream_not_buffered(sock):
    hold = threading.Event()
    upstream = FakeAnthropic([{"sse": text_answer(), "hold": hold}])
    with serve(upstream) as up, _gateway(up, sock) as gw, httpx2.Client() as client:
        with client.stream("POST", gw.url + "/v1/messages?beta=true", content=BODY,
                           headers=HEADERS, timeout=10) as r:
            chunks = r.iter_raw()
            first = next(chunks)
            # The client has the first event while the upstream still holds the last.
            assert first.startswith(b"event: message_start")
            assert not hold.is_set()
            hold.set()
            rest = b"".join(chunks)
    assert (first + rest) == b"".join(sse_bytes(e, d) for e, d in text_answer())


def test_headers_and_body_unchanged(sock):
    upstream = FakeAnthropic()
    with serve(upstream) as up, _gateway(up, sock) as gw, httpx2.Client() as client:
        r = client.post(gw.url + "/v1/messages?beta=true", content=BODY, headers=HEADERS, timeout=10)
        assert r.status_code == 200
    sent = [(n.decode().lower(), v.decode()) for n, v in r.request.headers.raw]
    seen = upstream.seen[0]
    assert seen["method"] == "POST" and seen["target"] == "/v1/messages?beta=true"
    assert seen["body"] == BODY
    got = [(n.decode(), v.decode()) for n, v in seen["headers"]]
    for pair in HEADERS:
        assert pair in got, pair
    assert [v for n, v in got if n == "anthropic-beta"] == ["beta-one", "beta-two"]
    # Exactly what the client sent, but for the host and the connection header.
    expected = [(n, v) for n, v in sent if n not in ("host", "connection")]
    assert sorted(got) == sorted(expected + [("host", f"127.0.0.1:{up.port}")])


def test_error_body_and_retry_headers_unchanged(sock):
    error = b'{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}'
    headers = [(b"content-type", b"application/json"), (b"x-should-retry", b"true"),
               (b"retry-after", b"7"), (b"anthropic-ratelimit-unified-status", b"rejected"),
               (b"anthropic-ratelimit-unified-reset", b"1800000000")]
    upstream = FakeAnthropic([{"status": 529, "headers": headers, "body": error}])
    with serve(upstream) as up, _gateway(up, sock) as gw, httpx2.Client() as client:
        r = client.post(gw.url + "/v1/messages", content=BODY, headers=HEADERS, timeout=10)
    assert r.status_code == 529
    assert r.content == error
    for name, value in headers:
        assert r.headers[name.decode()] == value.decode()


def test_compressed_answer_passes_as_is(sock):
    packed = gzip.compress(b'{"type":"message","content":[]}')
    headers = [(b"content-type", b"application/json"), (b"content-encoding", b"gzip"),
               (b"content-length", str(len(packed)).encode())]
    upstream = FakeAnthropic([{"status": 200, "headers": headers, "body": packed}])
    with serve(upstream) as up, _gateway(up, sock) as gw, httpx2.Client() as client:
        with client.stream("POST", gw.url + "/v1/messages", content=BODY,
                           headers=HEADERS + [("accept-encoding", "gzip")], timeout=10) as r:
            raw = b"".join(r.iter_raw())
    assert raw == packed
    assert r.headers["content-encoding"] == "gzip"


def test_origin_refused(sock):
    upstream = FakeAnthropic()
    with serve(upstream) as up, _gateway(up, sock) as gw, httpx2.Client() as client:
        r = client.post(gw.url + "/v1/messages", content=BODY,
                        headers=HEADERS + [("origin", "https://example.com")], timeout=10)
    assert r.status_code == 403
    assert upstream.seen == []


def test_recorder_down_calls_complete(sock):
    # Nothing listens on the socket, and the outbox is tiny so it fills.
    upstream = FakeAnthropic()
    with serve(upstream) as up, _gateway(up, sock, outbox_bytes=4096) as gw, httpx2.Client() as client:
        for _ in range(5):
            r = client.post(gw.url + "/v1/messages", content=BODY, headers=HEADERS, timeout=10)
            assert r.status_code == 200
            assert r.content.endswith(sse_bytes("message_stop", {"type": "message_stop"}))
    assert len(upstream.seen) == 5


def test_copies_hold_no_credentials(sock):
    upstream = FakeAnthropic()
    with Collector(sock) as rec:
        with serve(upstream) as up, _gateway(up, sock) as gw, httpx2.Client() as client:
            client.post(gw.url + "/v1/messages", content=BODY,
                        headers=HEADERS + [("x-api-key", "synthetic-key"), ("cookie", "c=synthetic")], timeout=10)
            rec.wait_for(lambda: len(rec.of("event")) == 2)
    for header, payload in rec.messages:
        assert b"synthetic-token" not in payload and b"synthetic-key" not in payload
        assert b"c=synthetic" not in payload


def test_connection_named_headers_not_forwarded(sock):
    upstream = FakeAnthropic()
    with serve(upstream) as up, _gateway(up, sock) as gw, httpx2.Client() as client:
        client.post(gw.url + "/v1/messages", content=BODY, timeout=10,
                    headers=HEADERS + [("connection", "keep-alive, x-hop"), ("x-hop", "1")])
    names = [n.decode().lower() for n, _ in upstream.seen[0]["headers"]]
    assert "x-hop" not in names and "x-claude-code-session-id" in names
