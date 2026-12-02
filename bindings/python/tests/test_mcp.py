"""flowd.contrib.mcp: a Flow program served to a real MCP client.

Every test here drives the server through the ``mcp`` SDK's own client,
in-process and then once over stdio, and the module is skipped when the SDK is
not installed. ``test_mcp_schema.py`` covers what needs only the IR.
"""

import json
import os
import sys
from pathlib import Path

import pytest

mcp = pytest.importorskip("mcp")
anyio = pytest.importorskip("anyio")

from flowd import Runtime, load_ir  # noqa: E402
from flowd.contrib.mcp import mcp_server  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
PKG_ROOT = Path(__file__).resolve().parents[1]


def _ir(name):
    return str(FIXTURES / f"{name}.ir.json")


def onboard_host(calls=None):
    Onboard = load_ir(_ir("onboard"))

    class Impl(Onboard):
        def credit_check(self, id):
            return 750 if id == "ok" else 100

        def record_decision(self, id, approved):
            if calls is not None:
                calls.append((id, approved))
            return True

    return Impl()


def triage_host():
    Triage = load_ir(_ir("triage"))

    class Impl(Triage):
        def risk_check(self, amount):
            return {"score": amount // 100, "flagged": amount > 1000}

    return Impl()


def score_host(score=10):
    Score = load_ir(_ir("score"))

    class Impl(Score):
        def risk_check(self, amount):
            return {"score": score, "flagged": False}

    return Impl()


def gate_host():
    Gate = load_ir(_ir("gate"))

    class Impl(Gate):
        def await_human_approval(self, prompt):
            return None  # the runtime intercepts this tool

    return Impl()


def session(runtime, body):
    """Run ``await body(client)`` against ``runtime`` served in-process."""

    async def go():
        async with mcp.Client(mcp_server(runtime)) as client:
            return await body(client)

    return anyio.run(go)


def test_listing_matches_the_ir(tmp_path):
    with Runtime(onboard_host(), trace_dir=str(tmp_path)) as rt:
        tools = session(rt, lambda c: c.list_tools()).tools
    by_name = {t.name: t for t in tools}
    assert list(by_name) == ["onboard", "flow_trace", "flow_replay", "flow_resume"]
    assert by_name["onboard"].annotations.read_only_hint is False
    assert by_name["flow_trace"].annotations.read_only_hint is True
    assert by_name["onboard"].input_schema["required"] == ["id", "amount"]
    assert "credit_check (deterministic)" in by_name["onboard"].description
    assert "record_decision (mutation)" in by_name["onboard"].description


def test_call_runs_the_flow_and_names_its_record(tmp_path):
    with Runtime(onboard_host(), trace_dir=str(tmp_path)) as rt:
        res = session(rt, lambda c: c.call_tool("onboard", {"id": "ok", "amount": 9000}))
    assert res.is_error is False
    out = res.structured_content
    assert out["status"] == "complete"
    assert out["output"] == {"approved": True, "score": 750}
    assert (tmp_path / "onboard" / out["execution_id"] / "manifest.json").is_file()
    assert json.loads(res.content[0].text) == out


def test_scalar_flow_takes_its_input_property(tmp_path):
    with Runtime(triage_host(), trace_dir=str(tmp_path)) as rt:
        res = session(rt, lambda c: c.call_tool("triage", {"input": 750}))
    assert res.structured_content["output"] == 2


def ledger_host(posted):
    Ledger = load_ir(_ir("ledger"))

    class Impl(Ledger):
        def read_balance(self, account):
            return 100

        def post_entry(self, account, amount):
            posted.append((account, amount))
            return 100 + amount

    return Impl()


def test_multi_flow_program_serves_each_flow_with_its_own_hint(tmp_path):
    posted = []

    async def body(c):
        tools = await c.list_tools()
        read = await c.call_tool("balance", {"account": "ops"})
        write = await c.call_tool("transfer", {"account": "ops", "amount": 25, "memo": "refund"})
        return tools, read, write

    with Runtime(ledger_host(posted), trace_dir=str(tmp_path)) as rt:
        tools, read, write = session(rt, body)
    hints = {t.name: t.annotations.read_only_hint for t in tools.tools}
    assert hints["balance"] is True and hints["post"] is False and hints["transfer"] is False
    assert read.structured_content["output"] == 100 and posted == [("ops", 25)]
    assert write.structured_content["output"] == {"balance": 125, "memo": "refund"}
    assert (tmp_path / "transfer" / write.structured_content["execution_id"]).is_dir()


def test_trace_returns_what_each_step_saw(tmp_path):
    async def body(c):
        run = await c.call_tool("onboard", {"id": "ok", "amount": 9000})
        return await c.call_tool("flow_trace", {"execution_id": run.structured_content["execution_id"]})

    with Runtime(onboard_host(), trace_dir=str(tmp_path)) as rt:
        trace = session(rt, body).structured_content
    assert trace["flow"] == "onboard" and trace["status"] == "complete"
    assert trace["output_hash"].startswith("sha256:")
    by_tool = {n["tool"]: n for n in trace["nodes"] if "tool" in n}
    assert by_tool["credit_check"]["effect"] == "deterministic"
    assert by_tool["credit_check"]["invocations"] == [{"inputs": {"id": "ok"}, "output": 750}]
    assert by_tool["record_decision"]["effect"] == "mutation"
    assert by_tool["record_decision"]["invocations"][0]["inputs"] == {"id": "ok", "approved": True}


def test_a_type_error_is_a_tool_error_and_the_server_keeps_serving(tmp_path):
    async def body(c):
        bad = await c.call_tool("triage", {"input": "seven"})
        good = await c.call_tool("triage", {"input": 50})
        return bad, good

    with Runtime(triage_host(), trace_dir=str(tmp_path)) as rt:
        bad, good = session(rt, body)
    assert bad.is_error is True and "expected int" in bad.content[0].text
    assert good.is_error is False and good.structured_content["output"] == 1


@pytest.mark.parametrize("args", [{}, {"input": 1, "extra": 2}, {"amount": 1}])
def test_scalar_flow_rejects_any_other_argument_shape(tmp_path, args):
    with Runtime(triage_host(), trace_dir=str(tmp_path)) as rt:
        res = session(rt, lambda c: c.call_tool("triage", args))
    assert res.is_error is True


def test_unknown_tool_is_a_protocol_error(tmp_path):
    async def body(c):
        try:
            await c.call_tool("nope", {})
        except mcp.MCPError as exc:
            return exc
        return None

    with Runtime(triage_host(), trace_dir=str(tmp_path)) as rt:
        exc = session(rt, body)
    assert exc is not None and exc.code == -32602  # JSON-RPC "invalid params"
    assert "unknown tool" in exc.message


@pytest.mark.parametrize("bad", ["../../secret", "../../etc", "exec_../x", "exec_1/../../x", "", "exec_" + "9" * 80, 7])
def test_execution_id_cannot_leave_the_trace_root(tmp_path, bad):
    # A manifest sits outside the trace root, and the flow directory exists,
    # so "../../secret" would resolve to it if the id were used unchecked.
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "manifest.json").write_text("{}")

    async def body(c):
        await c.call_tool("triage", {"input": 50})
        return await c.call_tool("flow_trace", {"execution_id": bad})

    with Runtime(triage_host(), trace_dir=str(tmp_path / "traces")) as rt:
        res = session(rt, body)
    assert (tmp_path / "traces" / "triage" / "../../secret/manifest.json").is_file()
    assert res.is_error is True
    assert "not a Flow execution id" in res.content[0].text


def test_unrecorded_execution_id_is_a_tool_error(tmp_path):
    with Runtime(triage_host(), trace_dir=str(tmp_path)) as rt:
        res = session(rt, lambda c: c.call_tool("flow_trace", {"execution_id": "exec_2000_01_01_000001"}))
    assert res.is_error is True and "no recorded run" in res.content[0].text


def test_suspended_run_resumes_with_a_decision(tmp_path):
    decision = {"approver": "compliance@example.com", "ok": True}

    async def body(c):
        first = await c.call_tool("gate", {"input": "approve transfer?"})
        second = await c.call_tool(
            "flow_resume", {"token": first.structured_content["token"], "decision": decision}
        )
        return first, second

    with Runtime(gate_host(), trace_dir=str(tmp_path)) as rt:
        first, second = session(rt, body)
    assert first.structured_content["status"] == "suspended"
    assert second.structured_content == {
        "status": "complete",
        "output": decision,
        "execution_id": second.structured_content["execution_id"],
    }
    assert second.structured_content["execution_id"] != first.structured_content["execution_id"]
    assert len(list((tmp_path / "gate").glob("exec_*"))) == 2


def test_a_token_resumes_once(tmp_path):
    decision = {"approver": "compliance@example.com", "ok": True}

    async def body(c):
        first = await c.call_tool("gate", {"input": "approve transfer?"})
        args = {"token": first.structured_content["token"], "decision": decision}
        return await c.call_tool("flow_resume", args), await c.call_tool("flow_resume", args)

    with Runtime(gate_host(), trace_dir=str(tmp_path)) as rt:
        second, third = session(rt, body)
    assert second.is_error is False and second.structured_content["status"] == "complete"
    assert third.is_error is True and "already been used" in third.content[0].text
    assert len(list((tmp_path / "gate").glob("exec_*"))) == 2


def test_the_client_never_sees_or_supplies_a_path_as_a_token(tmp_path):
    """The token is the runtime's own id, flow/execution/id. Anything else a
    client sends back is refused by the runtime, which opens no path it is
    given."""
    outside = tmp_path / "outside.json"

    async def body(c):
        first = await c.call_tool("gate", {"input": "approve?"})
        token = first.structured_content["token"]
        raw = tmp_path / "traces" / "gate" / token.split("/")[1] / "suspensions" / (token.split("/")[2] + ".json")
        outside.write_bytes(raw.read_bytes())  # a real suspension, copied out of the root
        bad = [
            "/etc/passwd",
            str(raw),                       # the runtime's own path form
            str(outside),
            "gate/" + token.split("/")[1] + "/../../../outside",
            "nope/" + "/".join(token.split("/")[1:]),
            "gate/exec_2000_01_01_000001/" + token.split("/")[2],
            7,
        ]
        refused = [await c.call_tool("flow_resume", {"token": b, "decision": {"approver": "x", "ok": True}}) for b in bad]
        return first, raw, refused

    with Runtime(gate_host(), trace_dir=str(tmp_path / "traces")) as rt:
        first, raw, refused = session(rt, body)
    token = first.structured_content["token"]
    assert raw.is_file() and str(tmp_path) not in token and not token.startswith("/")
    assert token.split("/")[:2] == ["gate", first.structured_content["execution_id"]]
    assert all(r.is_error for r in refused)
    assert all("token" in r.content[0].text for r in refused)
    # Nothing was resumed: the suspended record is still the only one, anywhere.
    assert [p.name for p in (tmp_path / "traces" / "gate").iterdir()] == [first.structured_content["execution_id"]]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["outside.json", "traces"]


def test_execution_id_is_the_runs_own_when_another_writer_shares_the_root(tmp_path):
    Triage = load_ir(_ir("triage"))
    other = "exec_2099_01_01_ffffff"

    class Impl(Triage):
        def risk_check(self, amount):
            # Another process recording into the same trace root mid-run.
            (tmp_path / "triage" / other).mkdir(parents=True, exist_ok=True)
            return {"score": 1, "flagged": False}

    async def body(c):
        run = await c.call_tool("triage", {"input": 50})
        trace = await c.call_tool("flow_trace", {"execution_id": run.structured_content["execution_id"]})
        replay = await c.call_tool("flow_replay", {"execution_id": run.structured_content["execution_id"]})
        return run, trace, replay

    with Runtime(Impl(), trace_dir=str(tmp_path)) as rt:
        res, trace, replay = session(rt, body)
    assert res.is_error is False and res.structured_content["output"] == 1
    execution_id = res.structured_content["execution_id"]
    assert execution_id != other
    manifest = json.loads((tmp_path / "triage" / execution_id / "manifest.json").read_text())
    assert manifest["execution_id"] == execution_id and manifest["status"] == "complete"
    assert trace.structured_content["execution_id"] == execution_id
    assert replay.is_error is False and replay.structured_content["identical"] is True


def test_suspended_run_names_its_record_when_another_writer_shares_the_root(tmp_path):
    (tmp_path / "gate" / "exec_2099_01_01_ffffff").mkdir(parents=True)
    decision = {"approver": "a@b", "ok": True}

    async def body(c):
        first = await c.call_tool("gate", {"input": "approve?"})
        (tmp_path / "gate" / "exec_2099_01_02_ffffff").mkdir()
        second = await c.call_tool(
            "flow_resume", {"token": first.structured_content["token"], "decision": decision}
        )
        return first.structured_content, second.structured_content

    with Runtime(gate_host(), trace_dir=str(tmp_path)) as rt:
        first, second = session(rt, body)
    status = lambda r: json.loads(
        (tmp_path / "gate" / r["execution_id"] / "manifest.json").read_text())["status"]
    assert status(first) == "suspended" and status(second) == "complete"


def test_named_parameter_flow_rejects_an_argument_it_does_not_declare(tmp_path):
    posted = []
    with Runtime(ledger_host(posted), trace_dir=str(tmp_path)) as rt:
        res = session(rt, lambda c: c.call_tool("post", {"account": "ops", "amount": 5, "force": True}))
    assert res.is_error is True and "force" in res.content[0].text
    assert posted == []


def test_replay_restores_the_record_and_never_repeats_a_mutation(tmp_path):
    calls = []

    async def body(c):
        run = await c.call_tool("onboard", {"id": "ok", "amount": 9000})
        return await c.call_tool("flow_replay", {"execution_id": run.structured_content["execution_id"]})

    with Runtime(onboard_host(calls), trace_dir=str(tmp_path)) as rt:
        rep = session(rt, body).structured_content
    assert rep["identical"] is True and rep["changes"] == []
    assert rep["output"] == {"approved": True, "score": 750}
    assert calls == [("ok", True)]  # once, by the original run


def test_replay_against_another_model_reports_what_moved(tmp_path):
    class V2:
        name = "stub-v2"

        def supports_model(self, model_id):
            return model_id == "risk-v2"

        def invoke(self, model_id, request_json):
            return {"score": 99, "flagged": True}

    async def body(c):
        run = await c.call_tool("score", {"input": 750})
        return await c.call_tool(
            "flow_replay",
            {"execution_id": run.structured_content["execution_id"], "model": "risk-v2"},
        )

    with Runtime(score_host(10), trace_dir=str(tmp_path)) as rt:
        rt.register_provider(V2())
        rep = session(rt, body).structured_content
    assert rep["output"] == 99 and rep["output_changed"] is True
    moved = [c for c in rep["changes"] if c["kind"] == "model_call"]
    assert moved[0]["model_before"] == "risk-v1" and moved[0]["model_after"] == "risk-v2"


def test_concurrent_calls_each_get_their_own_record(tmp_path):
    async def body(c):
        results = []

        async def one(amount):
            results.append(await c.call_tool("triage", {"input": amount}))

        async with anyio.create_task_group() as tg:
            for amount in range(0, 2400, 100):
                tg.start_soon(one, amount)
        return results

    with Runtime(triage_host(), trace_dir=str(tmp_path)) as rt:
        results = session(rt, body)
    assert len(results) == 24 and not any(r.is_error for r in results)
    ids = {r.structured_content["execution_id"] for r in results}
    assert len(ids) == 24
    assert ids == {p.name for p in (tmp_path / "triage").iterdir()}


def test_tool_less_runtime_serves_records_only(tmp_path):
    with Runtime(score_host(), trace_dir=str(tmp_path)) as rt:
        run = session(rt, lambda c: c.call_tool("score", {"input": 750})).structured_content

    async def body(c):
        tools = await c.list_tools()
        trace = await c.call_tool("flow_trace", {"execution_id": run["execution_id"]})
        try:
            await c.call_tool("flow_resume", {"token": "score/exec_1/ab", "decision": 1})
            resume = None
        except mcp.MCPError as exc:
            resume = exc
        return tools, trace, resume

    with Runtime.open(_ir("score"), trace_dir=str(tmp_path)) as rt:
        tools, trace, resume = session(rt, body)
    assert [t.name for t in tools.tools] == ["flow_trace", "flow_replay"]
    assert trace.structured_content["status"] == "complete"
    assert resume is not None and "unknown tool" in resume.message


def test_over_stdio_from_the_command_line(tmp_path, caplog):
    """The whole path: a subprocess started the documented way, JSON-RPC over
    its stdin/stdout, a listing, a run, and the record read back. The host
    prints at import and from inside a tool; none of it may land on the wire."""
    params = mcp.StdioServerParameters(
        command=sys.executable,
        args=["-m", "flowd.contrib.mcp", "--host", "mcp_host:Host", "--trace-dir", str(tmp_path)],
        # Unbuffered, so a print reaches fd 1 the moment it happens.
        env={**os.environ, "PYTHONUNBUFFERED": "1",
             "PYTHONPATH": os.pathsep.join([str(PKG_ROOT), str(FIXTURES)])},
    )

    async def go():
        async with mcp.Client(params) as c:
            tools = await c.list_tools()
            run = await c.call_tool("onboard", {"id": "no", "amount": 1})
            trace = await c.call_tool(
                "flow_trace", {"execution_id": run.structured_content["execution_id"]}
            )
            return c.server_info.name, tools, run, trace

    with caplog.at_level("DEBUG"):
        name, tools, run, trace = anyio.run(go)
    assert not [r for r in caplog.records if "parse" in r.getMessage().lower()]
    assert name == "flow-onboard"
    assert [t.name for t in tools.tools][0] == "onboard"
    assert run.structured_content["output"] == {"approved": False, "score": 100}
    assert trace.structured_content["execution_id"] == run.structured_content["execution_id"]
