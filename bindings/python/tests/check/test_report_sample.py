"""The playground's report preview sample, rendered by Python.

``conformance/report/sample.md`` is what ``flowd.check`` renders for the
synthetic check in ``conformance/report/sample.json``. ``web/verify.js`` holds
the playground's JavaScript report to it; this test holds Python to it, so
the two cannot drift apart.
"""

import json
from pathlib import Path

import pytest

from flowd.check.report import render_markdown
from flowd.check.verdict import SETS, decide

_HERE = Path(__file__).resolve()
REPO = _HERE.parents[4] if len(_HERE.parents) > 4 else _HERE.parent  # bindings/python/tests/check -> repo
SAMPLE = REPO / "conformance" / "report" / "sample.json"

# The release workflow runs these tests from a copy of tests/ alone.
pytestmark = pytest.mark.skipif(not SAMPLE.exists(), reason="needs the repository's conformance files")


def test_report_sample_matches_python():
    sample = json.loads(SAMPLE.read_text())
    by_session = {f"g{g}-{k}": {s: group[s] for s in SETS}
                  for g, group in enumerate(sample["groups"]) for k in range(group["sessions"])}
    v = decide(by_session, eligible=sample["eligible"], capped=sample["capped"], tools_called=sample["tools_called"])
    assert render_markdown(v, sha=sample["sha"], model=sample["model"]) == \
        (REPO / "conformance" / "report" / "sample.md").read_text()
