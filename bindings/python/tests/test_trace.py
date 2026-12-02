"""Programmatic trace inspection: open_trace / Trace / Node."""

import glob
from pathlib import Path

import pytest

from flowd import Runtime, diff_traces, load_ir, open_trace


def _ir(name):
    return str(Path(__file__).parent / "fixtures" / f"{name}.ir.json")


def run_score(tmp_path, score=10):
    Score = load_ir(_ir("score"))

    class Impl(Score):
        def risk_check(self, amount):
            return {"score": score, "flagged": False}

    with Runtime(Impl(), trace_dir=str(tmp_path)) as rt:
        rt.run(750)
    return glob.glob(str(tmp_path / "score" / "exec_*"))[0]


def test_manifest_fields(tmp_path):
    t = open_trace(run_score(tmp_path))
    assert t.flow == "score"
    assert t.status == "complete"
    assert t.input == 750
    assert t.output == 10
    assert t.ir_hash.startswith("sha256:")
    assert t.output_hash.startswith("sha256:")
    assert set(t.budget) >= {"tokens_in", "tokens_out", "cost_cents"}


def test_nodes_and_model_call(tmp_path):
    t = open_trace(run_score(tmp_path))
    kinds = {n.node_kind for n in t.nodes}
    assert {"input", "output", "model_call"} <= kinds
    mc = t.model_calls[0]
    assert mc.model == "risk-v1"
    assert mc.effect_level == "model"
    assert mc.output == {"score": 10, "flagged": False}
    assert mc.invocations[0].inputs == {"amount": 750}


def test_node_lookup(tmp_path):
    t = open_trace(run_score(tmp_path))
    assert t.node("n0").node_kind == "input"
    assert t.node("does-not-exist") is None


def test_missing_manifest_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        open_trace(tmp_path)  # empty dir, no manifest.json


def test_argument_shaped_like_a_value_reference_reads_back_unchanged(tmp_path):
    # The writer stores tool arguments as plain JSON, never wrapped, so an
    # argument {"hash": ...} is data, not a content address.
    Lookup = load_ir(_ir("lookup"))

    class Impl(Lookup):
        def lookup(self, ref):
            return 7

    with Runtime(Impl(), trace_dir=str(tmp_path)) as rt:
        assert rt.run({"hash": "sha256:not-a-stored-value"}) == 7
    t = open_trace(glob.glob(str(tmp_path / "lookup_ref" / "exec_*"))[0])
    call = next(n for n in t.nodes if n.node_kind == "tool_call")
    assert call.invocations[0].inputs == {"ref": {"hash": "sha256:not-a-stored-value"}}
    assert t.input == {"hash": "sha256:not-a-stored-value"}


def _snapshot(directory):
    root = Path(directory)
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_open_trace_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("FLOWD_AUDIT_LOG", raising=False)
    run = run_score(tmp_path / "a")
    before = _snapshot(run)
    open_trace(run)
    with Runtime.open(_ir("score"), trace_dir=str(tmp_path / "b")) as rt:
        rt.replay(run, str(tmp_path / "b"))
    replayed = glob.glob(str(tmp_path / "b" / "score" / "exec_*"))[0]
    diff_traces(run, replayed)
    assert _snapshot(run) == before
