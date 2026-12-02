"""The top-level onboarding example and the bindings' copies stay one flow."""

import json
import re
import subprocess
from pathlib import Path

import pytest

from flowd import Runtime, load_ir

REPO = Path(__file__).resolve().parents[3]
TOP = REPO / "examples" / "onboarding"
COPIES = [
    REPO / "bindings" / "python" / "examples" / "onboarding",
    REPO / "bindings" / "typescript" / "examples" / "onboarding",
]


def _ir(path):
    """A compiled IR without the two fields that depend on where and when."""
    ir = json.loads(Path(path).read_text())
    ir.pop("compiled_at", None)
    ir.pop("source_file", None)
    return ir


def _code(path):
    """A .flow source without comments and layout."""
    lines = (re.sub(r"#.*", "", line) for line in Path(path).read_text().splitlines())
    return [" ".join(line.split()) for line in lines if line.strip()]


def test_top_level_ir_records_the_top_level_source():
    ir = json.loads(TOP.with_suffix(".ir.json").read_text())
    assert ir["source_file"] == "examples/onboarding.flow"


@pytest.mark.parametrize("copy", COPIES, ids=["python", "typescript"])
def test_binding_copy_is_the_same_flow(copy):
    assert _code(copy.with_suffix(".flow")) == _code(TOP.with_suffix(".flow"))
    assert _ir(copy.with_suffix(".ir.json")) == _ir(TOP.with_suffix(".ir.json"))


def test_checked_in_ir_matches_the_source(tmp_path):
    flowc = REPO / "flowc" / "flowc"
    if not flowc.exists():
        pytest.skip("flowc is not built")
    out = tmp_path / "onboarding.ir.json"
    subprocess.run(
        [str(flowc), "examples/onboarding.flow", "-o", str(out)], cwd=REPO, check=True
    )
    assert _ir(out) == _ir(TOP.with_suffix(".ir.json"))
    assert json.loads(out.read_text())["source_file"] == "examples/onboarding.flow"


def test_top_level_ir_runs_with_a_host(tmp_path):
    calls = []

    class Host(load_ir(str(TOP.with_suffix(".ir.json")))):
        def fetch_credit(self, id):
            calls.append("fetch_credit")
            return {"score": 760, "history_years": 9}

        def assess_risk(self, report, amount):
            calls.append("assess_risk")
            return {"approve": True, "band": "LOW", "rationale": "score 760"}

        def notify_applicant(self, email, band):
            calls.append("notify_applicant")
            return True

    with Runtime(Host(), trace_dir=str(tmp_path)) as rt:
        out = rt.run({"id": "cust_42", "email": "alice@example.com", "amount": 15000})
    assert out == {"approve": True, "band": "LOW", "rationale": "score 760"}
    assert calls == ["fetch_credit", "assess_risk", "notify_applicant"]


def test_top_level_ir_runs_with_stub_tools(tmp_path):
    flowd = REPO / "flowd" / "flowd"
    if not flowd.exists():
        pytest.skip("flowd is not built")
    done = subprocess.run(
        [str(flowd), "run", "examples/onboarding.ir.json", "--trace-dir", str(tmp_path),
         "--input", '{"id":"cust_42","email":"alice@example.com","amount":15000}'],
        cwd=REPO, check=True, capture_output=True, text=True,
    )
    assert json.loads(done.stdout) == {"approve": False, "band": "", "rationale": ""}
    levels = [
        json.loads(p.read_text())["effect_level"]
        for p in sorted(tmp_path.glob("onboard/*/nodes/n*.json"))
    ]
    assert levels == ["pure", "deterministic", "model", "mutation", "pure"]
