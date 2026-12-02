"""Tool labels against the shared cases in conformance/labels/ (read from the checkout)."""

import json
from pathlib import Path

import pytest

from flowd.session.labels import label_tool, rules

CASES_DIR = Path(__file__).resolve().parents[4] / "conformance" / "labels"
FILES = sorted(CASES_DIR.glob("*.json"))
CASES = [(f.name, c) for f in FILES for c in json.loads(f.read_text())["cases"]]


def test_cases_exist_for_each_step():
    assert {f.name for f in FILES} >= {"claude_code.json", "names.json", "descriptions.json", "user.json"}
    for f in FILES:
        assert json.loads(f.read_text())["rules_version"] == rules()["version"]


@pytest.mark.parametrize("name,case", CASES, ids=[f"{n}:{c['tool']['name']}" for n, c in CASES])
def test_case(name, case):
    user = {(e["tool"], e["sha256"]): e["label"] for e in case.get("user", [])}
    got = label_tool(case["tool"], user)
    assert {"label": got.label, "source": got.source} == case["want"]
