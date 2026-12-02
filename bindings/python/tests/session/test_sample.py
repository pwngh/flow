"""The playground's session sample, read by the Python reader.

``conformance/sessions/hr-assistant.expected.json`` says what the reader and
the chain rules report for ``web/samples/hr-assistant.session.jsonl``.
``web/verify.js`` holds the playground's JavaScript reader to it; this test
holds the Python reader to it, so a change to either reader, the sample or the
expected file that makes them disagree fails here. Both files are written by
``scripts/make_session_sample.py``.
"""

import json
from pathlib import Path

import pytest

from flowd.session import read_session
from flowd.session.chains import derive

_HERE = Path(__file__).resolve()
REPO = _HERE.parents[4] if len(_HERE.parents) > 4 else _HERE.parent  # bindings/python/tests/session -> repo
EXPECTED = REPO / "conformance" / "sessions" / "hr-assistant.expected.json"
SAMPLE = REPO / "web" / "samples" / "hr-assistant.session.jsonl"

# The release workflow runs these tests from a copy of tests/ alone.
pytestmark = pytest.mark.skipif(not EXPECTED.exists(), reason="needs the repository's conformance files")


def _report(path, key):
    session = read_session(path, key)
    derived = derive(session)
    return {
        "key_hex": key.hex(),
        "status": session.status,
        "reasons": session.reasons,
        "events": len(session.events),
        "side": derived.side,
        "chains": [{
            "first_n": c.first_n, "prompt_id": c.prompt_id, "request_class": c.request_class,
            "model": c.model, "status": c.status, "reasons": c.reasons,
            "rounds": [{"request_n": r.request_n, "response_n": r.response_n, "ok": r.ok, "attempts": r.attempts}
                       for r in c.rounds],
            "tool_calls": [{"id": t.id, "name": t.name, "input": t.input, "round": t.round,
                            "answered": t.answered, "result": t.result, "is_error": t.is_error}
                           for t in c.tool_calls],
        } for c in derived.chains],
    }


def test_hr_assistant_sample_matches_expected():
    expected = json.loads(EXPECTED.read_text())
    key = bytes.fromhex(expected["key_hex"])
    assert (REPO / "web" / "samples" / "hr-assistant.key").read_text().strip() == expected["key_hex"]
    assert _report(SAMPLE, key) == expected


def test_hr_assistant_sample_rejects_a_lost_event(tmp_path):
    expected = json.loads(EXPECTED.read_text())
    lines = SAMPLE.read_bytes().splitlines(keepends=True)
    kept = [line for line in lines if json.loads(line).get("n") != 3]
    assert len(kept) == len(lines) - 1
    damaged = tmp_path / "damaged.jsonl"
    damaged.write_bytes(b"".join(kept))
    assert read_session(damaged, bytes.fromhex(expected["key_hex"])).status == "invalid"
