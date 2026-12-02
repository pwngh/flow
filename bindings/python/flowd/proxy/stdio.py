"""Stdio MCP proxy.

    python -m flowd.proxy.stdio --server <name> -- <command> [args...]

Starts the MCP server with the same environment, folder and stderr, and copies
whole lines both ways, flushing each one. Nothing in the path is parsed. A copy
of every line is offered to the recorder over a Unix socket; the proxy never
waits on it. With no recorder, or a slow one, copies are dropped and their
numbers still advance, so the record shows the loss. There is one connection
attempt per run.

SIGTERM and SIGINT are passed to the server, which gets 2 s before SIGKILL.
The server's exit code is passed through. ``FLOW_RECORD=0`` runs the server
in place of the proxy.

Standard library only.

Copies use the recorder socket protocol (``flowd.session.wire``) on
``$FLOW_HOME/recorder.sock``, with ``source`` ``"proxy"``; ``file`` (12 hex)
names this run's record:

- ``{"type": "hello", "source": "proxy", "version", "server", "file",
  "agent_session", "size": 0}``
- ``{"type": "event", "source": "proxy", "server", "file", "n",
  "dir": "to_server" | "to_client", "ms", "size"}`` followed by the line's
  exact bytes
- ``{"type": "seal", "source": "proxy", "server", "file", "count", "exit",
  "size": 0}``
"""

from __future__ import annotations

import os
import queue
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time

from ..session import wire
from ..session.home import flow_home

QUEUE_BYTES = 64 * 1024 * 1024
KILL_AFTER_S = 2.0


def socket_path() -> str:
    return str(wire.socket_path(flow_home()))


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class Copier:
    """Numbers each line and hands it to a sender thread without blocking.

    The number is taken and the copy queued under one lock, before the line
    is forwarded, so copies reach the recorder in the order they passed.
    """

    def __init__(self, server: str, path: str):
        self.path = path
        self.n = 0
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._bytes = 0
        self._lock = threading.Lock()
        self._idle = threading.Event()
        self._idle.set()
        self._closed = False
        self._who = {"source": "proxy", "server": server, "file": secrets.token_hex(6)}
        self._hello = {"type": "hello", "version": wire.VERSION, **self._who,
                       "agent_session": os.environ.get("CLAUDE_CODE_SESSION_ID")}
        threading.Thread(target=self._send_loop, daemon=True).start()

    def offer(self, direction: str, line: bytes) -> None:
        with self._lock:
            if self._closed:
                return
            self.n += 1
            if self._bytes + len(line) > QUEUE_BYTES:
                return  # dropped; the number still advances
            self._bytes += len(line)
            self._idle.clear()
            self._queue.put((self.n, direction, _now_ms(), line))

    def finish(self, exit_code: int, wait_s: float = 0.2) -> None:
        with self._lock:
            self._closed = True
            self._idle.clear()
            self._queue.put((None, self.n, exit_code, b""))
        self._idle.wait(wait_s)

    def _send_loop(self) -> None:
        sock = None
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(0.2)
            sock.connect(self.path)
            sock.settimeout(None)
            sock.sendall(wire.encode(self._hello))
        except OSError:
            sock = None  # no recorder: every copy is dropped
        while True:
            n, a, b, line = self._queue.get()
            if n is None:
                message = wire.encode({"type": "seal", **self._who, "count": a, "exit": b})
            else:
                message = wire.encode({"type": "event", **self._who, "n": n, "dir": a, "ms": b},
                                      line)
            if sock is not None:
                try:
                    sock.sendall(message)
                except OSError:
                    sock = None
            with self._lock:
                self._bytes -= len(line)
                if self._queue.empty():
                    self._idle.set()


def _pump(src, dst, direction: str, copier: Copier, on_eof) -> None:
    try:
        for line in iter(src.readline, b""):
            copier.offer(direction, line)
            dst.write(line)
            dst.flush()
    except (OSError, ValueError):
        pass
    finally:
        on_eof()


def _usage() -> int:
    sys.stderr.write("usage: python -m flowd.proxy.stdio --server <name> -- <command> [args...]\n")
    return 2


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if len(argv) < 4 or argv[0] != "--server" or argv[2] != "--":
        return _usage()
    server, command = argv[1], argv[3:]

    if os.environ.get("FLOW_RECORD") == "0":
        os.execvp(command[0], command)

    try:
        child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    except OSError as exc:
        sys.stderr.write(f"flowd.proxy: cannot start {command[0]}: {exc.strerror}\n")
        return 127

    def forward(signum, _frame):
        try:
            child.send_signal(signum)
        except OSError:
            return
        timer = threading.Timer(KILL_AFTER_S, lambda: child.poll() is None and child.kill())
        timer.daemon = True
        timer.start()

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)

    copier = Copier(server, socket_path())
    out_done = threading.Event()

    def output_done():
        # The client sees end of output as soon as the server's output ends.
        try:
            sys.stdout.buffer.flush()
            os.close(sys.stdout.fileno())
        except OSError:
            pass
        out_done.set()

    def close_child_stdin():
        try:
            child.stdin.close()
        except OSError:
            pass

    threading.Thread(target=_pump, daemon=True, args=(
        sys.stdin.buffer, child.stdin, "to_server", copier, close_child_stdin)).start()
    threading.Thread(target=_pump, daemon=True, args=(
        child.stdout, sys.stdout.buffer, "to_client", copier, output_done)).start()

    rc = child.wait()
    out_done.wait()  # every byte the server wrote reaches the client
    copier.finish(rc)
    if rc < 0:  # the server died of a signal: die of the same one
        try:
            signal.signal(-rc, signal.SIG_DFL)
        except (OSError, ValueError):
            pass
        os.kill(os.getpid(), -rc)
    os._exit(rc & 0xFF if rc >= 0 else 1)


if __name__ == "__main__":
    sys.exit(main())
