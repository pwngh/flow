"""Milestone 3's run script, offline with its scripted model."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PKG = Path(__file__).resolve().parents[1]


def test_replay_done_when_offline(tmp_path):
    script = ROOT / "scripts" / "replay_done_when.py"
    if not script.exists():
        pytest.skip("needs the checkout's scripts folder (the wheel test runs without it)")
    out = tmp_path / "run"
    run = subprocess.run([sys.executable, str(script), "--out", str(out), "--sessions", "10",
                          "--models", "claude-a", "claude-b", "--fake"], capture_output=True, text=True,
                         timeout=120, env={**os.environ, "PYTHONPATH": str(PKG)})
    assert run.returncode == 0, run.stderr
    report = json.loads((out / "report.json").read_text())
    assert report["chains_eligible"] == 10
    calibration, candidate = report["runs"]["calibration"], report["runs"]["candidate"]
    assert calibration["sets"]["candidate"] == {"stable": 10}
    assert calibration["tools_called"] == candidate["tools_called"] == 0
    assert not calibration["inconclusive"] and not candidate["inconclusive"]
    assert report["runs"]["cap stop"]["inconclusive"] is True
    assert candidate["usage"]["claude-b"]["calls"] > 0
