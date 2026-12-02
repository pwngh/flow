#!/usr/bin/env python3
"""Measure the latency `flow gateway` adds to a streamed Messages call.

    python scripts/measure_gateway.py [--requests 1000] [--json out.json]

Starts, each as its own process on this machine: a fake Anthropic upstream
(bindings/python/tests/fixtures/fake_anthropic.py, a synthetic answer in the
documented event shapes), `flow recorder` and `flow gateway`, all with a
temporary FLOW_HOME. Then it sends the same streamed request alternately
straight to the upstream and through the gateway, and reports the time to
the first byte and to the last byte, p50 and p99, for each path and the
difference. Prints the machine and the commit. Synthetic data only; nothing
leaves the machine.

Run it with the Python that has `pwngh-flow[gateway]` installed.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "bindings" / "python" / "tests" / "fixtures"

BODY = json.dumps({
    "model": "claude-sonnet-4-5", "max_tokens": 256, "stream": True,
    "messages": [{"role": "user", "content": "Synthetic question for the latency measurement."}],
}).encode()
HEADERS = {"content-type": "application/json", "anthropic-version": "2023-06-01",
           "x-claude-code-session-id": "measure-1"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_port(port: int, proc: subprocess.Popen, seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"a process exited early: {proc.args}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise SystemExit(f"nothing answered on port {port}")


def _percentile(values: list[float], p: float) -> float:
    values = sorted(values)
    k = (len(values) - 1) * p / 100
    lo = int(k)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def _one(client, url: str) -> tuple[float, float, bytes]:
    """Milliseconds from sending to the first and to the last body chunk."""
    start = time.perf_counter()
    first = last = None
    data = bytearray()
    with client.stream("POST", url, content=BODY, headers=HEADERS, timeout=30) as r:
        for chunk in r.iter_raw():
            if chunk:
                last = time.perf_counter()
                first = first or last
                data += chunk
    return (first - start) * 1000, (last - start) * 1000, bytes(data)


def _commit() -> str:
    try:
        out = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain"],
                               capture_output=True, text=True).stdout.strip()
        return out + ("+changes" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _machine() -> str:
    cpu = platform.processor() or platform.machine()
    if sys.platform == "darwin":
        try:
            cpu = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                                 capture_output=True, text=True).stdout.strip() or cpu
            return f"{cpu}, macOS {platform.mac_ver()[0]}, Python {platform.python_version()}"
        except OSError:
            pass
    return f"{cpu}, {platform.system()} {platform.release()}, Python {platform.python_version()}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--requests", type=int, default=1000, help="requests per path (default 1000)")
    parser.add_argument("--warmup", type=int, default=50)
    parser.add_argument("--json", help="also write the results here")
    args = parser.parse_args()

    import httpx2

    import flowd

    # The children run `python -m flowd`, so the installed flowd must be this checkout's.
    source = (REPO / "bindings" / "python" / "flowd" / "__init__.py").resolve()
    if Path(flowd.__file__).resolve() != source:
        raise SystemExit(f"flowd is imported from {flowd.__file__}, not this checkout; "
                         "install this checkout (pip install -e bindings/python[gateway]) first")

    home = Path(tempfile.mkdtemp(prefix="flow-measure-"))
    os.chmod(home, 0o700)
    env = {**os.environ, "FLOW_HOME": str(home)}
    up_port, gw_port = _free_port(), _free_port()
    upstream_code = (
        "import sys, uvicorn\n"
        f"sys.path.insert(0, {str(FIXTURES)!r})\n"
        "from fake_anthropic import FakeAnthropic\n"
        f"uvicorn.run(FakeAnthropic(), host='127.0.0.1', port={up_port}, log_level='warning',"
        " access_log=False, server_header=False, date_header=False)\n"
    )
    procs = []
    try:
        procs.append(subprocess.Popen([sys.executable, "-c", upstream_code], env=env))
        procs.append(subprocess.Popen([sys.executable, "-m", "flowd", "recorder"], env=env))
        _wait_port(up_port, procs[0])
        deadline = time.monotonic() + 20
        while not (home / "recorder.sock").exists():
            if time.monotonic() > deadline:
                raise SystemExit("the recorder did not start")
            time.sleep(0.05)
        procs.append(subprocess.Popen([sys.executable, "-m", "flowd", "gateway", "--port", str(gw_port),
                                       "--upstream", f"http://127.0.0.1:{up_port}"], env=env))
        _wait_port(gw_port, procs[2])

        direct_url = f"http://127.0.0.1:{up_port}/v1/messages?beta=true"
        gateway_url = f"http://127.0.0.1:{gw_port}/v1/messages?beta=true"
        results = {"direct": {"first": [], "last": []}, "gateway": {"first": [], "last": []}}
        with httpx2.Client(trust_env=False) as client:  # never through a proxy
            for _ in range(args.warmup):
                _one(client, direct_url)
                _one(client, gateway_url)
            for _ in range(args.requests):
                # Alternate, so drift on the machine hits both paths alike.
                for name, url in (("direct", direct_url), ("gateway", gateway_url)):
                    first, last, data = _one(client, url)
                    if not data.endswith(b'data: {"type":"message_stop"}\n\n'):
                        raise SystemExit(f"{name}: the stream did not end with message_stop")
                    results[name]["first"].append(first)
                    results[name]["last"].append(last)

        procs[2].terminate()  # seals the session
        procs[2].wait(20)
        time.sleep(0.5)
        files = list((home / "sessions").rglob("*.jsonl"))
    finally:
        for p in reversed(procs):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()

    from flowd.session import read_session
    from flowd.session.home import read_key

    key = read_key(home)
    sealed = sum(read_session(f, key).status == "sealed" for f in files)
    events = sum(len(read_session(f, key).events) for f in files)
    shutil.rmtree(home, ignore_errors=True)

    summary = {"machine": _machine(), "commit": _commit(), "requests_per_path": args.requests,
               "recorded_events": events, "sealed_files": sealed, "files": len(files)}
    for point in ("first", "last"):
        # Each gateway request is paired with the direct request just before
        # it; "added" is the percentile of those per-pair differences.
        added = [g - d for d, g in zip(results["direct"][point], results["gateway"][point])]
        for p in (50, 99):
            summary[f"{point}_byte_p{p}_ms"] = {
                "direct": round(_percentile(results["direct"][point], p), 3),
                "gateway": round(_percentile(results["gateway"][point], p), 3),
                "added": round(_percentile(added, p), 3),
            }
        summary[f"{point}_byte_mean_added_ms"] = round(statistics.mean(added), 3)

    print(f"Machine: {summary['machine']}")
    print(f"Commit: {summary['commit']}")
    print(f"Streamed requests per path: {args.requests} (after {args.warmup} warm-up each)")
    print(f"Recorded: {events} events in {len(files)} file(s), {sealed} sealed")
    print()
    print("| Point | Percentile | Direct (ms) | Through the gateway (ms) | Added, per pair (ms) |")
    print("| --- | --- | --- | --- | --- |")
    for point, label in (("first", "First body chunk"), ("last", "Last body chunk")):
        for p in (50, 99):
            row = summary[f"{point}_byte_p{p}_ms"]
            print(f"| {label} | p{p} | {row['direct']:.3f} | {row['gateway']:.3f} | {row['added']:.3f} |")
    if args.json:
        Path(args.json).write_text(json.dumps(summary, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
