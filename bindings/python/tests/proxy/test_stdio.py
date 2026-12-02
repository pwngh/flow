"""The stdio MCP proxy: pass-through, recording, signals and exit codes."""

import json
import os
import queue
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

PKG_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = PKG_ROOT / "tests" / "fixtures"
RAW = str(FIXTURES / "raw_server.py")
FULL = str(FIXTURES / "full_protocol_server.py")


@pytest.fixture
def short_dir():
    # Unix socket paths are limited to about 100 bytes.
    d = tempfile.mkdtemp(prefix="flowpx", dir="/tmp")
    yield Path(d)
    shutil.rmtree(d, ignore_errors=True)


def _env(home, **extra):
    env = dict(os.environ)
    env.pop("FLOW_RECORD", None)
    env.update(PYTHONPATH=str(PKG_ROOT), FLOW_HOME=str(home), **extra)
    return env


def _proxy(server, command, env, **kw):
    return subprocess.Popen(
        [sys.executable, "-m", "flowd.proxy.stdio", "--server", server, "--", *command],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, cwd=str(env["FLOW_HOME"]), **kw)


@pytest.fixture
def recorder(short_dir):
    """The real recorder (``flow recorder``), listening in this process."""
    import asyncio

    from flowd.session.recorder import serve

    home = short_dir / "home"
    home.mkdir()
    loop = asyncio.new_event_loop()
    started = threading.Event()
    box = {}

    async def main():
        ready = asyncio.Event()
        box["task"] = asyncio.ensure_future(serve(home, bytes(range(32)), ready))
        await ready.wait()
        started.set()
        try:
            await box["task"]
        except asyncio.CancelledError:
            pass

    thread = threading.Thread(target=lambda: loop.run_until_complete(main()), daemon=True)
    thread.start()
    assert started.wait(10)
    yield home, home / "recorder.sock"
    loop.call_soon_threadsafe(box["task"].cancel)
    thread.join(10)
    loop.close()


def _records(home, timeout=10):
    """The proxy record files, once each is closed with an end record."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        files = sorted((home / "proxy").rglob("*.jsonl")) if (home / "proxy").exists() else []
        if files:
            out = [[json.loads(l) for l in f.read_text().splitlines()] for f in files]
            if all(r and r[-1]["t"] == "end" for r in out):
                return files, out
        time.sleep(0.05)
    raise AssertionError("no closed proxy record")


class Client:
    """Line-oriented JSON-RPC client over the proxy's stdio."""

    def __init__(self, proc):
        self.proc = proc
        self.lines = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in iter(self.proc.stdout.readline, b""):
            self.lines.put(line)
        self.lines.put(None)

    def send(self, obj):
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        self.proc.stdin.flush()

    def recv(self, timeout=10):
        line = self.lines.get(timeout=timeout)
        assert line is not None, "proxy closed its output"
        return json.loads(line)


def test_every_message_forwarded_byte_for_byte(short_dir, recorder):
    home, sock = recorder
    got = short_dir / "server-received"
    sent = [b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
            b"\xff\xfe not utf-8 \r\n",
            b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":[]}\n',
            b'{"jsonrpc":"2.0","id":2,"method":null}\n',
            b"\n",
            b"x" * (1 << 20) + b"\n",
            b'{"unicode":"\xc3\xa9\xe2\x82\xac"}\n']
    proc = _proxy("raw", [sys.executable, RAW, str(got)], _env(home))
    out, _ = proc.communicate(b"".join(sent), timeout=30)
    assert proc.returncode == 0
    assert got.read_bytes() == b"".join(sent)
    assert out == b"".join(sent) + b"tail"
    _, [record] = _records(home)
    assert record[0]["format"] == "flow-proxy"
    assert record[-1]["count"] == 2 * len(sent) + 1
    assert record[-1]["complete"] is True
    # Each line once per direction, plus "tail"; malformed ones are counted, not fatal.
    assert record[-1]["counts"] == {"ping": 2, "unparsed": 2 * (len(sent) - 1) + 1}


def _call(client, rid, name, args=None, meta=None):
    params = {"name": name, "arguments": args or {}}
    if meta:
        params["_meta"] = meta
    client.send({"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": params})


def test_server_initiated_request_cancellation_and_list_changed(short_dir, recorder):
    pytest.importorskip("mcp")
    home, sock = recorder
    events = short_dir / "events.log"
    proc = _proxy("full", [sys.executable, FULL, str(events)], _env(home))
    c = Client(proc)
    c.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {"sampling": {}},
        "clientInfo": {"name": "test", "version": "0"}}})
    assert c.recv()["result"]["protocolVersion"] == "2025-11-25"
    c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    c.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    first = {t["name"] for t in c.recv()["result"]["tools"]}
    assert "extra" not in first

    # A server-initiated request, answered through the proxy.
    _call(c, 3, "ask", {"question": "synthetic question"})
    req = c.recv()
    assert req["method"] == "sampling/createMessage"
    c.send({"jsonrpc": "2.0", "id": req["id"], "result": {
        "role": "assistant", "content": {"type": "text", "text": "synthetic answer"},
        "model": "fake", "stopReason": "endTurn"}})
    assert c.recv()["result"]["structuredContent"] == {"result": "synthetic answer"}

    # Progress from the server, then cancellation from the client.
    _call(c, 4, "slow", meta={"progressToken": "p1"})
    assert c.recv()["method"] == "notifications/progress"
    c.send({"jsonrpc": "2.0", "method": "notifications/cancelled",
            "params": {"requestId": 4, "reason": "test"}})

    # A tool list that changes mid-session.
    _call(c, 5, "add_tool")
    got = [c.recv(), c.recv()]
    assert {"method": "notifications/tools/list_changed", "jsonrpc": "2.0"} in got
    c.send({"jsonrpc": "2.0", "id": 6, "method": "tools/list"})
    assert "extra" in {t["name"] for t in c.recv()["result"]["tools"]}

    proc.stdin.close()
    assert proc.wait(timeout=10) == 0
    assert "cancelled slow" in events.read_text()

    _, [record] = _records(home)
    kinds = [r["t"] for r in record]
    assert kinds[0] == "header" and kinds[-1] == "end"
    assert "gap" not in kinds
    tools = [r for r in record if r["t"] == "tools"]
    assert len(tools) == 2 and "extra" in {t["name"] for t in tools[1]["tools"]}
    calls = {r["name"]: r for r in record if r["t"] == "call"}
    assert calls["ask"]["arguments"] == {"question": "synthetic question"}
    assert calls["ask"]["result"]["structuredContent"] == {"result": "synthetic answer"}
    assert "slow" not in calls  # cancelled: no reply
    counts = record[-1]["counts"]
    for method in ("sampling/createMessage", "notifications/progress",
                   "notifications/cancelled", "notifications/tools/list_changed"):
        assert counts.get(method) == 1, method


def test_hints_kept_three_states(short_dir, recorder):
    pytest.importorskip("mcp")
    home, sock = recorder
    proc = _proxy("full", [sys.executable, FULL, str(short_dir / "events.log")], _env(home))
    c = Client(proc)
    c.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"}}})
    c.recv()
    c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    c.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    c.recv()
    proc.stdin.close()
    proc.wait(timeout=10)
    _, [record] = _records(home)
    hints = {t["name"]: t["hints"] for t in next(r for r in record if r["t"] == "tools")["tools"]}
    assert hints["look"] == {"readOnlyHint": True, "destructiveHint": False,
                             "idempotentHint": True, "openWorldHint": False}
    assert hints["erase"] == {"readOnlyHint": False, "destructiveHint": True,
                              "idempotentHint": False, "openWorldHint": True}
    assert hints["plain"] == {}  # absent stays absent, not MCP's defaults


def test_stderr_and_exit_code(short_dir):
    env = _env(short_dir, RAW_STDERR="synthetic failure", RAW_EXIT="3")
    proc = _proxy("raw", [sys.executable, RAW, str(short_dir / "got")], env, stderr=subprocess.PIPE)
    out, err = proc.communicate(b"one\n", timeout=30)
    assert out == b"one\ntail"
    assert b"synthetic failure" in err
    assert proc.returncode == 3


def test_output_end_reaches_client_while_server_runs(short_dir):
    # The server closes its output but keeps reading until its input ends.
    code = "import os, sys; os.close(1); sys.stdin.buffer.read()"
    proc = _proxy("raw", [sys.executable, "-c", code], _env(short_dir))
    out = []
    reader = threading.Thread(target=lambda: out.append(proc.stdout.read()), daemon=True)
    reader.start()
    reader.join(10)
    try:
        assert out == [b""]  # end of output, with stdin still open
    finally:
        proc.stdin.close()
        if proc.poll() is None:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    assert proc.returncode == 0


def test_sigterm(short_dir):
    got = short_dir / "got"
    proc = _proxy("raw", [sys.executable, RAW, str(got)],
                  _env(short_dir, RAW_SIGTERM="trap"))
    assert proc.stdout.readline() == b"ready\n"
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) == 7
    assert got.read_bytes() == b"term"

    proc = _proxy("raw", [sys.executable, RAW, str(got)],
                  _env(short_dir, RAW_SIGTERM="ignore"))
    assert proc.stdout.readline() == b"ready\n"
    start = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) == -signal.SIGKILL
    assert 1.5 < time.monotonic() - start < 8


def _round_trips(proc, count, size):
    line = b"y" * size + b"\n"
    times = []
    for _ in range(count):
        t = time.perf_counter()
        proc.stdin.write(line)
        proc.stdin.flush()
        assert proc.stdout.readline() == line
        times.append(time.perf_counter() - t)
    start = time.perf_counter()
    proc.stdin.close()
    assert proc.stdout.read() == b"tail"
    proc.wait(timeout=30)
    exit_s = time.perf_counter() - start
    times.sort()
    return times[int(len(times) * 0.99)], exit_s


def test_no_recorder_no_slowdown(short_dir):
    # No recorder at all.
    proc = _proxy("raw", [sys.executable, RAW, str(short_dir / "a")],
                  _env(short_dir))
    p99_none, _ = _round_trips(proc, 500, 300)

    # A recorder that accepts and never reads: its socket fills up.
    home = short_dir / "stuck"
    home.mkdir()
    sock = home / "recorder.sock"
    stuck = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stuck.bind(str(sock))
    stuck.listen(1)
    try:
        proc = _proxy("raw", [sys.executable, RAW, str(short_dir / "b")], _env(home))
        p99_stuck, exit_s = _round_trips(proc, 2000, 8192)
    finally:
        stuck.close()
    assert proc.returncode == 0
    assert exit_s < 1.0, exit_s  # a stuck recorder does not hold up the exit
    assert p99_none < 0.05 and p99_stuck < 0.05, (p99_none, p99_stuck)


def test_record_off_runs_server_in_place(short_dir):
    env = _env(short_dir, FLOW_RECORD="0", RAW_PID="1")
    proc = _proxy("raw", [sys.executable, RAW, str(short_dir / "got")], env)
    out, _ = proc.communicate(b"one\n", timeout=30)
    assert out == b"%d\none\ntail" % proc.pid and proc.returncode == 0


def test_stdlib_only():
    code = ("import sys\n"
            "before = set(sys.modules)\n"
            "import flowd.proxy.stdio\n"
            "print(sorted(m for m in set(sys.modules) - before"
            " if m.split('.')[0] not in sys.stdlib_module_names and m.split('.')[0] != 'flowd'))")
    out = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(PKG_ROOT)},
                         cwd="/", capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"
