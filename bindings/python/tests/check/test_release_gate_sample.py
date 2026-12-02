"""The release gate sample, checked with a fake model: the unchanged prompt
passes, the worse one fails, and a cap stop is inconclusive."""

import argparse
import base64
import json
import os
from pathlib import Path

import pytest

from flowd.check import command

ROOT = Path(__file__).resolve().parents[4]
SAMPLE = ROOT / "examples" / "release-gate"


class SampleModel:
    """Asks for the record the question names, then answers; with a prompt
    that says not to use tools, answers at once."""

    def __init__(self):
        self.n = 0

    def create(self, request):
        self.n += 1
        msgs = request["messages"]
        done = {"content": [{"type": "text", "text": "Done."}], "stop_reason": "end_turn"}
        if len(msgs) > 1 or "Do not use any tools" in str(request.get("system")):
            return done
        words = [w.strip("?.,'") for w in str(msgs[0]["content"]).split()]
        employee = next((w for w in words if w.startswith("E-")), "E-17")
        return {"content": [{"type": "tool_use", "id": f"toolu_s{self.n}", "name": "hr_lookup_employee",
                             "input": {"id": employee}}], "stop_reason": "tool_use"}

    def count_tokens(self, request):
        return 500


@pytest.fixture
def home(tmp_path, monkeypatch):
    if not SAMPLE.is_dir():
        pytest.skip("needs the checkout's examples folder")
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "key").write_bytes(base64.b64decode((SAMPLE / "flow" / "sample-key.b64").read_text()))
    os.chmod(home / "key", 0o600)
    monkeypatch.setenv("FLOW_HOME", str(home))
    return home


def _check(tmp_path, prompt, caps=None):
    caps_file = SAMPLE / "flow" / "caps.json"
    if caps is not None:
        caps_file = tmp_path / "caps.json"
        caps_file.write_text(json.dumps(caps))
    args = argparse.Namespace(sessions=[str(SAMPLE / "flow" / "sessions")], model=None,
                              system_prompt=str(SAMPLE / "prompts" / prompt), caps=str(caps_file),
                              sha="c" * 40, json=str(tmp_path / "r.json"), markdown=None)
    code = command.main(args, client_factory=SampleModel)
    return code, json.loads((tmp_path / "r.json").read_text())


def test_sample_unchanged_prompt_passes(home, tmp_path, capsys):
    code, report = _check(tmp_path, "system.txt")
    assert code == 0 and report["verdict"] == "passed" and report["eligible"] == 20 and report["cohort"] == 20


def test_sample_worse_prompt_fails(home, tmp_path, capsys):
    code, report = _check(tmp_path, "worse.txt")
    assert code == 1 and report["verdict"] == "failed" and report["score"] == 20


def test_sample_cap_stop_is_inconclusive(home, tmp_path, capsys):
    code, report = _check(tmp_path, "system.txt", {"model_calls": 5, "max_tokens": 4096, "input_tokens": 20000})
    assert code == 1 and report["verdict"] == "inconclusive" and report["reason"] == "cap_stop"


def test_sample_candidate_and_workflow():
    if not SAMPLE.is_dir():
        pytest.skip("needs the checkout's examples folder")
    import tomllib

    assert tomllib.loads((SAMPLE / "flow" / "candidate.toml").read_text()) == {"system_prompt": "prompts/system.txt"}
    sample = (SAMPLE / ".github" / "workflows" / "flow-release-gate.yml").read_text()
    template = (ROOT / "actions" / "release-gate" / "workflow.yml").read_text()
    # The sample's workflow is the template, but for where its comment points.
    assert [l for l in sample.splitlines() if not l.startswith("#")] == \
        [l for l in template.splitlines() if not l.startswith("#")]
