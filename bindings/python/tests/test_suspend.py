"""Suspension and resume against the built-in await_human_approval."""

import json

import pytest

from flowd import FlowdError, Runtime, Suspension, load_ir


def gate_runtime(tmp_path, ir):
    Gate = load_ir(ir("gate"))

    class Impl(Gate):
        def await_human_approval(self, prompt):
            return None  # runtime intercepts; this is never actually called

    return Runtime(Impl(), trace_dir=str(tmp_path))


def test_run_returns_suspension_with_token(tmp_path, ir):
    with gate_runtime(tmp_path, ir) as rt:
        result = rt.run("approve transfer?")
        assert isinstance(result, Suspension)
        assert isinstance(result.token, str) and result.token


def test_original_trace_is_suspended(tmp_path, ir):
    with gate_runtime(tmp_path, ir) as rt:
        rt.run("approve?")
    manifest = next((tmp_path / "gate").glob("*/manifest.json"))
    assert json.loads(manifest.read_text())["status"] == "suspended"


def test_resume_completes_with_decision(tmp_path, ir):
    with gate_runtime(tmp_path, ir) as rt:
        susp = rt.run("approve?")
        decision = {"approver": "compliance@example.com", "ok": True}
        assert susp.resume(decision) == decision


def test_resume_writes_a_new_trace(tmp_path, ir):
    with gate_runtime(tmp_path, ir) as rt:
        susp = rt.run("approve?")
        susp.resume({"approver": "a@b", "ok": False})
    # original (suspended) + resumed = two execution dirs
    execs = list((tmp_path / "gate").glob("exec_*"))
    assert len(execs) == 2


def gate2_runtime(tmp_path, ir, notified):
    Gate2 = load_ir(ir("gate2"))

    class Impl(Gate2):
        def await_human_approval(self, prompt):
            return None  # runtime intercepts

        def notify(self, who):
            notified.append(who)
            return True

    return Runtime(Impl(), trace_dir=str(tmp_path))


def test_steps_after_the_gate_run_on_resume(tmp_path, ir):
    notified = []
    with gate2_runtime(tmp_path, ir, notified) as rt:
        susp = rt.run("approve?")
        assert isinstance(susp, Suspension) and notified == []
        assert susp.resume({"approver": "ops", "ok": True}) is True
        resumed = tmp_path / "gate2" / rt.last_execution_id
    assert notified == ["ops"]  # the step after the gate ran, once
    manifest = json.loads((resumed / "manifest.json").read_text())
    assert manifest["status"] == "complete"
    kinds = [
        json.loads((resumed / "nodes" / f"n{i}.json").read_text())["node_kind"]
        for i in range(manifest["node_count"])
    ]
    assert kinds == ["input", "suspension", "tool_call", "output"]


def test_replay_of_a_suspended_and_of_a_resumed_record(tmp_path, ir):
    notified = []
    with gate2_runtime(tmp_path, ir, notified) as rt:
        susp = rt.run("approve?")
        suspended = tmp_path / "gate2" / rt.last_execution_id
        susp.resume({"approver": "ops", "ok": True})
        resumed = tmp_path / "gate2" / rt.last_execution_id
        # A suspended record has no output to replay.
        with pytest.raises(FlowdError) as exc:
            rt.replay(suspended, tmp_path / "rep")
        assert exc.value.code == "R158" and "suspended" in str(exc.value)
        # The resumed record replays; the decision and notify are restored.
        assert rt.replay(resumed, tmp_path / "rep") is True
    assert notified == ["ops"]


def test_token_is_an_id_not_a_path(tmp_path, ir):
    with gate_runtime(tmp_path, ir) as rt:
        susp = rt.run("approve?")
        execution_id = rt.last_execution_id
    assert str(tmp_path) not in susp.token and not susp.token.startswith("/")
    flow, execution, suspension = susp.token.split("/")
    assert (flow, execution) == ("gate", execution_id)
    assert (tmp_path / flow / execution / "suspensions" / f"{suspension}.json").is_file()


def test_a_fresh_runtime_resumes_by_token_and_only_once(tmp_path, ir):
    decision = {"approver": "a@b", "ok": True}
    with gate_runtime(tmp_path, ir) as rt:
        token = rt.run("approve?").token
    # Another Runtime on the same IR and trace_dir: a webhook, a later request.
    with gate_runtime(tmp_path, ir) as rt2:
        assert rt2.resume(token, decision) == decision
        with pytest.raises(FlowdError) as exc:
            rt2.resume(token, decision)
    assert exc.value.code == "R159"
    assert len(list((tmp_path / "gate").glob("exec_*"))) == 2  # no third record


def test_a_failed_resume_leaves_the_token_usable(tmp_path, ir):
    with gate_runtime(tmp_path, ir) as rt:
        susp = rt.run("approve?")
        with pytest.raises(FlowdError) as exc:
            susp.resume({"approver": 7})  # not an Approval
        assert exc.value.code != "R159"
        decision = {"approver": "a@b", "ok": True}
        assert susp.resume(decision) == decision


def test_resume_opens_no_path_the_caller_supplies(tmp_path, ir):
    traces = tmp_path / "traces"
    outside = tmp_path / "outside.json"
    with gate_runtime(traces, ir) as rt:
        token = rt.run("approve?").token
        flow, execution, suspension = token.split("/")
        record = traces / flow / execution / "suspensions" / f"{suspension}.json"
        outside.write_bytes(record.read_bytes())  # a real record, outside the root
        for bad in (
            str(record),                      # what the token used to be
            str(outside),
            f"{flow}/{execution}/../../../outside",
            f"{flow}/../{flow}/{execution}/{suspension}",
            f"nope/{execution}/{suspension}",
            f"{flow}/exec_2000_01_01_000001/{suspension}",
            "",
        ):
            with pytest.raises(FlowdError) as exc:
                rt.resume(bad, {"approver": "x", "ok": True})
            assert exc.value.code == "R155" and "token" in str(exc.value)
    # Nothing was resumed, and nothing was written outside the trace root.
    assert [p.name for p in (traces / "gate").iterdir()] == [execution]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["outside.json", "traces"]


def test_resume_with_a_redacted_model_step_before_the_gate(tmp_path, ir):
    Gate = load_ir(ir("gate_model"))

    class Impl(Gate):
        def summarize(self, text):
            return "summary of " + text

        def await_human_approval(self, prompt):
            return None

    with Runtime(Impl(), trace_dir=str(tmp_path)) as rt:
        rt.set_redactor(lambda data: data.replace(b"sk-secret", b"[REDACTED]"))
        susp = rt.run("key sk-secret")
        # The model step's recorded input differs from what resume
        # re-derives, because the redactor rewrote it. Resume restores
        # the step anyway, as same-model replay does.
        assert susp.resume({"approver": "ops", "ok": True}) is True
