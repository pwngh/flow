"""The recorder over its socket, end to end with the gateway. Synthetic data."""

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest

httpx2 = pytest.importorskip("httpx2")
pytest.importorskip("uvicorn")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from collector import short_socket_dir  # noqa: E402
from fake_anthropic import FakeAnthropic, serve  # noqa: E402
from sessions import KEY, Sim, body, sse, text, tool_result, tool_use, user  # noqa: E402

from flowd.gateway.server import Gateway  # noqa: E402
from flowd.session import read_session, wire  # noqa: E402
from flowd.session.chains import derive  # noqa: E402
from flowd.session.recorder import serve as serve_recorder  # noqa: E402


class RecorderThread:
    def __init__(self, home, redactor=None):
        self.home = home
        self.redactor = redactor
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        async def main():
            ready = asyncio.Event()
            self.task = asyncio.ensure_future(serve_recorder(self.home, KEY, ready, redactor=self.redactor))
            await ready.wait()
            self.ready.set()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

        self.loop.run_until_complete(main())

    def __enter__(self):
        self.thread.start()
        assert self.ready.wait(10)
        return self

    def __exit__(self, *exc):
        self.loop.call_soon_threadsafe(self.task.cancel)
        self.thread.join(10)


def _sse_events(raw: bytes):
    out = []
    for chunk in raw.decode().split("\n\n"):
        if chunk.strip():
            event = chunk.split("\n")[0][len("event: "):]
            out.append((event, json.loads(chunk.split("data: ", 1)[1])))
    return out


def _wait_sealed(home, timeout=10):
    deadline = time.monotonic() + timeout
    while True:
        files = list((home / "sessions").rglob("*.jsonl")) if (home / "sessions").exists() else []
        if files and read_session(files[0], KEY).status != "incomplete":
            return files
        assert time.monotonic() < deadline, "no sealed session file"
        time.sleep(0.02)


def test_end_to_end_tool_loop():
    home = short_socket_dir()
    q = "Which open Jira tickets mention the onboarding checklist?"
    call = tool_use("toolu_9", "jira_search", {"jql": "text ~ onboarding AND status = Open"})
    upstream = FakeAnthropic([
        {"sse": _sse_events(sse([text("Searching."), call], "tool_use"))},
        {"sse": _sse_events(sse([text("Two tickets: HR-1 and HR-2.")]))},
    ])
    headers = {"x-claude-code-session-id": "e2e-1", "x-claude-code-prompt-id": "p-1",
               "x-claude-code-request-class": "main", "anthropic-version": "2023-06-01",
               "authorization": "Bearer synthetic-token"}
    first = body([user(q)])
    second = body([user(q), {"role": "assistant", "content": [text("Searching."), call]},
                   {"role": "user", "content": [tool_result("toolu_9", "HR-1, HR-2")]}])
    with RecorderThread(home), serve(upstream) as up:
        with serve(Gateway(up.url, KEY, wire.socket_path(home))) as gw, httpx2.Client() as client:
            for b in (first, second):
                r = client.post(gw.url + "/v1/messages?beta=true", json=b, headers=headers, timeout=10)
                assert r.status_code == 200
        (path,) = _wait_sealed(home)
    s = read_session(path, KEY)
    assert s.status == "sealed", s.reasons
    assert s.header["upstream"] == up.url and s.header["agent"]["session_id"] == "e2e-1"
    assert [e["prompt_id"] for e in s.events] == ["p-1"] * 4
    assert b"synthetic-token" not in path.read_bytes()
    (c,) = derive(s).chains
    assert c.status == "eligible", c.reasons
    (t,) = c.tool_calls
    assert (t.name, t.input, t.result) == ("jira_search", call["input"], "HR-1, HR-2")
    assert c.rounds[-1].answer["content"] == [text("Two tickets: HR-1 and HR-2.")]


def test_copy_failing_its_hash_is_a_gap(tmp_path):
    sim = Sim(tmp_path)
    sim.call(body([user("Synthetic?")]))
    # A damaged copy: right number and chain, wrong bytes.
    real_hash = sim.recorder.key
    sim.recorder.key = bytes(32)
    sim.call(body([user("Synthetic again?")]))
    sim.recorder.key = real_hash
    sim.seal()
    s = sim.read()
    assert s.status == "invalid"
    assert any("hash check" in g["reason"] for g in s.gaps)


def test_recorder_started_mid_session_is_a_gap(tmp_path):
    sim = Sim(tmp_path)
    sim.lose()
    sim.lose()
    sim.call(body([user("Synthetic?")]))
    sim.seal()
    s = sim.read()
    assert s.status == "invalid" and len(s.gaps) == 1


def test_proxy_copies_go_to_their_own_record():
    import json as _json
    import os
    import subprocess

    home = short_socket_dir()
    server = ("import sys, json\n"
              "for line in sys.stdin:\n"
              "    m = json.loads(line)\n"
              "    print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'tools': [\n"
              "        {'name': 'lookup', 'inputSchema': {'type': 'object'}, 'annotations': {'readOnlyHint': True}}]}}),"
              " flush=True)\n")
    with RecorderThread(home):
        request = _json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
        out = subprocess.run([sys.executable, "-m", "flowd.proxy.stdio", "--server", "hr", "--",
                              sys.executable, "-c", server], input=request.encode(), capture_output=True,
                             env={**os.environ, "FLOW_HOME": str(home)}, timeout=20)
        assert out.returncode == 0, out.stderr
        deadline = time.monotonic() + 10
        while not list((home / "proxy").rglob("*.jsonl")) if (home / "proxy").exists() else True:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        (path,) = list((home / "proxy").rglob("*.jsonl"))
        while b'"t":"end"' not in path.read_bytes():
            assert time.monotonic() < deadline
            time.sleep(0.02)
    lines = [_json.loads(x) for x in path.read_text().splitlines()]
    assert lines[0]["format"] == "flow-proxy"
    (tools,) = [x for x in lines if x["t"] == "tools"]
    assert tools["tools"][0]["hints"] == {"readOnlyHint": True}
    assert lines[-1]["complete"] is True
    assert not (home / "sessions").exists()
