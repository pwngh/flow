"""The gateway numbers and chains every event, and seals each session."""

import json
import sys
from pathlib import Path

import pytest

httpx2 = pytest.importorskip("httpx2")
pytest.importorskip("uvicorn")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from collector import Collector, short_socket_dir  # noqa: E402
from fake_anthropic import FakeAnthropic, serve  # noqa: E402

from flowd.gateway.server import Gateway  # noqa: E402
from flowd.session import SessionWriter, chain, read_session, wire  # noqa: E402

KEY = bytes(range(32))
BODY = json.dumps({"model": "claude-sonnet-4-5", "max_tokens": 64, "stream": True,
                   "messages": [{"role": "user", "content": "Synthetic question."}]}).encode()
HEADERS = [("content-type", "application/json"), ("x-claude-code-session-id", "sess-1")]


def _calls(gateway_kw, count, collector_wait):
    sock = short_socket_dir() / "recorder.sock"
    with Collector(sock) as rec:
        with serve(FakeAnthropic()) as up, serve(Gateway(up.url, KEY, sock, **gateway_kw)) as gw:
            with httpx2.Client() as client:
                for _ in range(count):
                    assert client.post(gw.url + "/v1/messages", content=BODY,
                                       headers=HEADERS, timeout=10).status_code == 200
            collector_wait(rec)
        # Leaving the gateway's block shuts it down, which seals.
        rec.wait_for(lambda: rec.of("seal"))
    return rec


def _write_like_the_recorder(tmp_path, messages):
    """Store what arrived, as the recorder will, and read it back."""
    path = tmp_path / "s.jsonl"
    w = SessionWriter(path, {"agent": {"name": "claude-code", "session_id": "sess-1"}, "data": "synthetic"})
    for header, payload in messages:
        if header["type"] == "event":
            body, meta = wire.split_payload(payload, header["body_size"])
            w.event({"n": header["n"], "event_hmac": header["event_hmac"], "chain_hmac": header["chain_hmac"],
                     "kind": meta["kind"], "prompt_id": None, "request_class": None, "agent_id": None,
                     "content": {"meta": meta, "body": body.decode()}, "redacted": []})
        elif header["type"] == "seal":
            w.seal(header["count"], header["last_hash"])
    return read_session(path, KEY)


def test_every_event_chained_and_sealed(tmp_path):
    rec = _calls({}, 2, lambda r: r.wait_for(lambda: len(r.of("event")) == 4))
    events = rec.of("event")
    assert [h["n"] for h, _ in events] == [1, 2, 3, 4]
    h = chain.H0
    for header, payload in events:
        # The recorder can check each copy against its keyed hash.
        assert header["event_hmac"] == chain.event_hash(KEY, payload).hex()
        h = chain.link(KEY, h, header["n"], bytes.fromhex(header["event_hmac"]))
        assert header["chain_hmac"] == h.hex()
    (seal, _), = rec.of("seal")
    assert seal["count"] == 4 and seal["last_hash"] == h.hex()
    assert len({h["file"] for h, _ in rec.messages if "file" in h}) == 1
    _, meta = wire.split_payload(events[1][1], events[1][0]["body_size"])
    assert meta["kind"] == "response" and meta["request_n"] == 1 and meta["complete"] is True
    assert _write_like_the_recorder(tmp_path, rec.messages).status == "sealed"


def test_numbers_and_hmac_advance_when_queue_drops(tmp_path):
    # Room for a request's copy, not for a streamed answer's.
    rec = _calls({"outbox_bytes": 1000}, 2, lambda r: r.wait_for(lambda: len(r.of("event")) == 2))
    events = rec.of("event")
    assert [h["n"] for h, _ in events] == [1, 3]
    (seal, _), = rec.of("seal")
    assert seal["count"] == 4
    s = _write_like_the_recorder(tmp_path, rec.messages)
    assert s.status == "invalid" and "event 2 is missing" in s.reasons


def test_seal_on_idle_and_shutdown():
    sock = short_socket_dir() / "recorder.sock"
    with Collector(sock) as rec:
        with serve(FakeAnthropic()) as up, serve(Gateway(up.url, KEY, sock, idle_seal=0.2)) as gw:
            with httpx2.Client() as client:
                client.post(gw.url + "/v1/messages", content=BODY, headers=HEADERS, timeout=10)
                rec.wait_for(lambda: len(rec.of("seal")) == 1)
                first = rec.of("seal")[0][0]
                assert first["session"] == "sess-1" and first["count"] == 2
                # The same session after its idle seal: a new file, from 1 again.
                client.post(gw.url + "/v1/messages", content=BODY, headers=HEADERS, timeout=10)
                rec.wait_for(lambda: len(rec.of("event")) == 4)
            # Shut down before the idle limit could pass again.
            gw.server.config.app.idle_seal = 3600
        rec.wait_for(lambda: len(rec.of("seal")) == 2)
    second = rec.of("seal")[1][0]
    assert second["file"] != first["file"] and second["count"] == 2
    assert [h["n"] for h, _ in rec.of("event")] == [1, 2, 1, 2]


def test_flow_gateway_seals_on_sigterm():
    import os
    import signal
    import subprocess
    import time

    from fake_anthropic import free_port

    home = short_socket_dir()
    port = free_port()
    with Collector(home / "recorder.sock") as rec, serve(FakeAnthropic()) as up:
        proc = subprocess.Popen(
            [sys.executable, "-c", "import sys; from flowd.cli import main; sys.exit(main())",
             "gateway", "--port", str(port), "--upstream", up.url],
            env={**os.environ, "FLOW_HOME": str(home)},
        )
        try:
            deadline = time.monotonic() + 10
            with httpx2.Client() as client:
                while True:
                    try:
                        r = client.post(f"http://127.0.0.1:{port}/v1/messages", content=BODY,
                                        headers=HEADERS, timeout=10)
                        break
                    except httpx2.ConnectError:
                        assert time.monotonic() < deadline, "gateway did not start"
                        time.sleep(0.05)
            assert r.status_code == 200
            rec.wait_for(lambda: len(rec.of("event")) == 2)
            proc.send_signal(signal.SIGTERM)
            # uvicorn shuts down gracefully, then re-raises the signal.
            assert proc.wait(10) in (0, -signal.SIGTERM)
        finally:
            proc.kill()
        rec.wait_for(lambda: rec.of("seal"))
    (seal, _), = rec.of("seal")
    assert seal["count"] == 2
    key = (home / "key").read_bytes()
    h = chain.H0
    for header, payload in rec.of("event"):
        h = chain.link(key, h, header["n"], chain.event_hash(key, payload))
    assert seal["last_hash"] == h.hex()
    assert oct(os.stat(home / "key").st_mode & 0o777) == "0o600"


def _response_meta(rec):
    (header, payload), = [m for m in rec.of("event") if m[0]["n"] == 2]
    return wire.split_payload(payload, header["body_size"])[1]


def test_client_leaving_stops_a_stalled_upstream():
    import threading

    stall = threading.Event()
    sock = short_socket_dir() / "recorder.sock"
    try:
        with Collector(sock) as rec:
            with serve(FakeAnthropic([{"sse": [], "stall": stall}])) as up, \
                    serve(Gateway(up.url, KEY, sock)) as gw, httpx2.Client() as client:
                with pytest.raises(httpx2.ReadTimeout):
                    client.post(gw.url + "/v1/messages", content=BODY, headers=HEADERS, timeout=0.3)
                # Recorded while the upstream still has not answered.
                rec.wait_for(lambda: len(rec.of("event")) == 2, timeout=3)
                assert not stall.is_set()
                meta = _response_meta(rec)
                assert meta["complete"] is False and meta["error"] == "client disconnected"
                stall.set()
    finally:
        stall.set()


def test_shutdown_cuts_an_open_stream_then_seals():
    import threading

    hold = threading.Event()
    sock = short_socket_dir() / "recorder.sock"
    from fake_anthropic import text_answer

    try:
        with Collector(sock) as rec, serve(FakeAnthropic([{"sse": text_answer(), "hold": hold}])) as up:
            gw = serve(Gateway(up.url, KEY, sock))
            gw.server.config.timeout_graceful_shutdown = 0.5
            with gw:
                got = []

                def call():
                    try:
                        with httpx2.Client() as client, client.stream(
                                "POST", gw.url + "/v1/messages", content=BODY, headers=HEADERS, timeout=10) as r:
                            for chunk in r.iter_raw():
                                got.append(chunk)
                    except httpx2.HTTPError:
                        pass

                t = threading.Thread(target=call)
                t.start()
                rec.wait_for(lambda: got)  # the stream is open
            t.join(10)
            rec.wait_for(lambda: rec.of("seal"))
            (seal, _), = rec.of("seal")
            assert seal["count"] == 2
            meta = _response_meta(rec)
            assert meta["complete"] is False and meta["error"] == "gateway stopped"
            hold.set()  # let the fake upstream finish before it stops
    finally:
        hold.set()


def test_idle_clock_counts_from_the_last_request():
    import threading
    import time

    from fake_anthropic import text_answer

    hold = threading.Event()
    sock = short_socket_dir() / "recorder.sock"
    with Collector(sock) as rec:
        with serve(FakeAnthropic([{"sse": text_answer(), "hold": hold}])) as up, \
                serve(Gateway(up.url, KEY, sock, idle_seal=0.5)) as gw, httpx2.Client() as client:
            threading.Timer(1.0, hold.set).start()  # the answer ends 1 s after the request
            client.post(gw.url + "/v1/messages", content=BODY, headers=HEADERS, timeout=10)
            ended = time.monotonic()
            rec.wait_for(lambda: rec.of("seal"))
            # Already past the idle limit: sealed as soon as the answer ended.
            assert time.monotonic() - ended < 0.4


def test_seal_queued_even_when_the_outbox_is_full():
    from flowd.gateway.server import Outbox

    box = Outbox(Path("/nonexistent"), limit=6400)  # a 100-byte reserve for seals
    assert box.offer(b"x" * 6400)
    assert not box.offer(b"y")
    assert box.offer(b"s" * 60, seal=True)
    assert box.offer(b"s" * 40, seal=True)
    assert not box.offer(b"s", seal=True)  # the reserve is used up too
    assert box.dropped == 2
