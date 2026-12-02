"""A stdio stand-in for an MCP server, standard library only.

``python raw_server.py <received-file>``. It appends every byte it reads to
the file and echoes each line back. At end of input it writes ``tail`` with
no newline, writes ``RAW_STDERR`` (if set) to stderr and exits with
``RAW_EXIT`` (default 0). With ``RAW_SIGTERM=trap`` it writes ``term`` to the
file and exits 7 on SIGTERM; with ``ignore`` it ignores SIGTERM. It prints
``ready`` once its handlers are set, and its process ID first if ``RAW_PID``
is set.
"""

import os
import signal
import sys

received = open(sys.argv[1], "ab", buffering=0)
if os.environ.get("RAW_PID"):
    sys.stdout.buffer.write(b"%d\n" % os.getpid())
    sys.stdout.buffer.flush()
mode = os.environ.get("RAW_SIGTERM")
if mode == "trap":
    def on_term(_s, _f):
        received.write(b"term")
        os._exit(7)
    signal.signal(signal.SIGTERM, on_term)
elif mode == "ignore":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode:
    sys.stdout.buffer.write(b"ready\n")
    sys.stdout.buffer.flush()

for line in iter(sys.stdin.buffer.readline, b""):
    received.write(line)
    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()

sys.stdout.buffer.write(b"tail")
sys.stdout.buffer.flush()
if os.environ.get("RAW_STDERR"):
    sys.stderr.write(os.environ["RAW_STDERR"])
sys.exit(int(os.environ.get("RAW_EXIT", "0")))
