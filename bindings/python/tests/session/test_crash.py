"""Crash safety: a session file cut off anywhere reads as incomplete, never as
sealed, and a lost event makes the seal fail. Synthetic data only."""

import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

from flowd.session import read_session

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PKG = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(FIXTURES))
from sessions import KEY, Sim, body, sse, text, user  # noqa: E402

CALLS = 30


def _check(home: Path) -> tuple[str, int]:
    """Every file under home reads as sealed-and-whole or incomplete."""
    files = list((home / "sessions").rglob("*.jsonl")) if (home / "sessions").exists() else []
    assert len(files) <= 1
    if not files:
        return "nothing written", 0
    s = read_session(files[0], KEY)
    assert s.status in ("sealed", "incomplete"), (s.status, s.reasons)
    if s.status == "sealed":
        assert len(s.events) == s.seal["count"] == 2 * CALLS
    return s.status, len(s.events)


def test_sigkill_at_random_points_never_misreads(tmp_path):
    rng = random.Random(20261202)
    env = {**os.environ, "PYTHONPATH": str(PKG)}
    outcomes = []
    pending = list(range(200))
    while pending:
        batch, pending = pending[:8], pending[8:]
        running = []
        for i in batch:
            home = tmp_path / f"h{i}"
            proc = subprocess.Popen([sys.executable, str(FIXTURES / "crash_child.py"), str(home), str(CALLS)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
            running.append((proc, home, rng.uniform(0.0, 0.15)))
        for proc, home, delay in running:
            assert proc.stdout.readline() == b"ready\n"
        for proc, home, delay in running:  # open the start gate for the whole batch at once
            proc.stdin.write(b"go\n")
            proc.stdin.flush()
        start = time.monotonic()
        for proc, home, delay in sorted(running, key=lambda r: r[2]):
            time.sleep(max(0.0, delay - (time.monotonic() - start)))
            proc.send_signal(signal.SIGKILL)
        for proc, home, delay in running:
            assert proc.wait(10) == -signal.SIGKILL  # killed, never a normal exit
            proc.stdin.close()
            proc.stdout.close()
            outcomes.append(_check(home))
    # Kills landed mid-session: files with some but not all of their events.
    partial = [n for status, n in outcomes if status == "incomplete" and 0 < n < 2 * CALLS]
    assert len(partial) > 50, outcomes


def test_cut_at_every_byte_never_reads_as_sealed(tmp_path):
    sim = Sim(tmp_path / "h")
    for i in range(3):
        sim.call(body([user(f"Synthetic question {i}?")]), sse([text("Answer.")]))
    sim.seal()
    whole = sim.path().read_bytes()
    assert read_session(sim.path(), KEY).status == "sealed"
    events = read_session(sim.path(), KEY).events
    # Where each event's line ends, newline included.
    ends, pos = [], 0
    for line in whole.split(b"\n")[:-1]:
        pos += len(line) + 1
        if b'"t":"event"' in line:
            ends.append(pos)
    cut = tmp_path / "cut.jsonl"
    for n in range(len(whole)):
        cut.write_bytes(whole[:n])
        s = read_session(cut, KEY)
        assert s.status == "incomplete", (n, s.status, s.reasons)
        # Every whole event before the cut is read back, and nothing more.
        assert s.events == events[: sum(e <= n for e in ends)], n


def test_lost_interior_or_final_event_fails_the_seal(tmp_path):
    sim = Sim(tmp_path / "h")
    for i in range(3):
        sim.call(body([user(f"Synthetic question {i}?")]), sse([text("Answer.")]))
    sim.seal()
    lines = sim.path().read_bytes().split(b"\n")[:-1]
    assert read_session(sim.path(), KEY).status == "sealed"
    event_lines = [i for i, line in enumerate(lines) if b'"t":"event"' in line]
    # The seal stays as it was; only an event line goes.
    for name, drop in (("interior", event_lines[2]), ("final", event_lines[-1])):
        path = tmp_path / f"{name}.jsonl"
        path.write_bytes(b"\n".join(line for i, line in enumerate(lines) if i != drop) + b"\n")
        s = read_session(path, KEY)
        assert s.status == "invalid" and not s.gaps, (name, s.reasons)
