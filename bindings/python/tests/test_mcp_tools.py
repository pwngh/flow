"""flowd.contrib.mcp_tools: a flow whose tools are served by a real MCP server.

Every test binds Flow tools to an ``mcp`` SDK server through the SDK's own
client, in-process and then once over stdio. The module is skipped when the
SDK is not installed.
"""

import glob
import os
import sys
import threading
from pathlib import Path

import pytest

mcp = pytest.importorskip("mcp")

from flowd import FlowdError, Runtime, diff_traces, load_ir, open_trace  # noqa: E402
from flowd.contrib.mcp_tools import McpToolError, Remote, mcp_tools  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
PKG_ROOT = Path(__file__).resolve().parents[1]
ONBOARDING = str(PKG_ROOT / "examples" / "onboarding.ir.json")

sys.path.insert(0, str(FIXTURES))
from mcp_remote import bureau  # noqa: E402


def _ir(name):
    return str(FIXTURES / f"{name}.ir.json")


def _threads():
    return [t for t in threading.enumerate() if t.name == "flowd-mcp-tools"]


def onboard_host(server, **kwargs):
    """The onboard fixture: a deterministic read, then a mutation."""
    return mcp_tools(
        _ir("onboard"),
        {"credit_check": (server, "score"), "record_decision": (server, "record")},
        **kwargs,
    )


def test_flow_runs_on_remote_tools_and_records_what_they_returned(tmp_path):
    calls = []
    with onboard_host(bureau(calls.append)) as host, Runtime(host, trace_dir=str(tmp_path)) as rt:
        out = rt.run({"id": "ok", "amount": 9000})
    assert out == {"approved": True, "score": 750}
    assert calls == ["score ok", "record ok True"]

    trace = open_trace(glob.glob(str(tmp_path / "onboard" / "exec_*"))[0])
    by_tool = {n.tool: n for n in trace.nodes if n.tool}
    assert by_tool["credit_check"].effect_level == "deterministic"
    assert by_tool["credit_check"].invocations[0].inputs == {"id": "ok"}
    assert by_tool["credit_check"].invocations[0].output == 750
    assert by_tool["record_decision"].effect_level == "mutation"
    assert by_tool["record_decision"].invocations[0].inputs == {"id": "ok", "approved": True}
    assert by_tool["record_decision"].invocations[0].output is True


def test_replay_does_not_call_the_remote_mutation_again(tmp_path):
    calls = []
    with onboard_host(bureau(calls.append)) as host, Runtime(host, trace_dir=str(tmp_path / "t")) as rt:
        out = rt.run({"id": "ok", "amount": 9000})
        original = glob.glob(str(tmp_path / "t" / "onboard" / "exec_*"))[0]
        assert calls == ["score ok", "record ok True"]
        replayed = rt.replay(original, str(tmp_path / "r"))
    assert replayed == out
    assert calls == ["score ok", "record ok True"]  # the server saw nothing new
    assert not diff_traces(original, glob.glob(str(tmp_path / "r" / "onboard" / "exec_*"))[0])


@pytest.mark.parametrize("remote, says", [
    ("score_unmarked", "does not say readOnlyHint is true"),
    ("score_and_log", "says readOnlyHint is false"),
    ("record", "does not say readOnlyHint is true"),
])
def test_deterministic_tool_refuses_a_remote_that_is_not_read_only(remote, says):
    server = bureau(lambda line: None)
    with pytest.raises(McpToolError) as err:
        mcp_tools(_ir("onboard"), {"credit_check": (server, remote), "record_decision": (server, "record")})
    message = str(err.value)
    assert "'credit_check' is declared deterministic" in message and says in message
    assert "assume_read_only=True" in message and "effect mutation" in message
    assert _threads() == []  # the refused host left nothing running


def test_assume_read_only_is_the_deliberate_override(tmp_path):
    calls = []
    server = bureau(calls.append)
    host = mcp_tools(_ir("onboard"), {
        "credit_check": Remote(server, "score_unmarked", assume_read_only=True),
        "record_decision": (server, "record"),
    })
    with host, Runtime(host, trace_dir=str(tmp_path)) as rt:
        assert rt.run({"id": "ok", "amount": 1}) == {"approved": True, "score": 750}
    assert calls == ["score_unmarked ok", "record ok True"]


def test_ir_may_be_a_load_ir_class_and_a_binding_may_be_a_server_alone(tmp_path):
    Onboard = load_ir(_ir("onboard"))
    calls = []
    server = bureau(calls.append)
    # The server has a tool called credit_check, so the name need not be given.
    host = mcp_tools(Onboard, {"credit_check": server, "record_decision": (server, "record")})
    with host, Runtime(host, trace_dir=str(tmp_path)) as rt:
        assert isinstance(host, Onboard)
        assert rt.run({"id": "ok", "amount": 1}) == {"approved": True, "score": 750}
    assert calls == ["credit_check ok", "record ok True"]


def test_remote_error_fails_the_run_and_the_trace_records_it(tmp_path):
    calls = []
    with onboard_host(bureau(calls.append)) as host, Runtime(host, trace_dir=str(tmp_path)) as rt:
        with pytest.raises(FlowdError) as err:
            rt.run({"id": "boom", "amount": 1})
        ok = rt.run({"id": "ok", "amount": 1})  # the host keeps working
    assert "record_decision" in str(err.value) and "ledger is down" in str(err.value)
    assert ok == {"approved": True, "score": 750}

    failed = [t for t in map(open_trace, glob.glob(str(tmp_path / "onboard" / "exec_*")))
              if t.status == "failed"]
    assert len(failed) == 1
    node = {n.tool: n for n in failed[0].nodes if n.tool}["record_decision"]
    assert node.invocations == [] and "ledger is down" in str(node.errors)


def test_every_flow_tool_must_be_bound():
    server = bureau(lambda line: None)
    with pytest.raises(McpToolError, match="record_decision is not bound"):
        mcp_tools(_ir("onboard"), {"credit_check": (server, "score")})
    with pytest.raises(McpToolError, match="no Flow tool named credit_chek"):
        mcp_tools(_ir("onboard"), {"credit_chek": (server, "score"), "record_decision": (server, "record")})
    assert _threads() == []


def test_binding_is_checked_against_the_servers_listing():
    server = bureau(lambda line: None)
    with pytest.raises(McpToolError) as missing:
        mcp_tools(_ir("onboard"), {"credit_check": (server, "nope"), "record_decision": (server, "record")})
    assert "has no such tool" in str(missing.value) and "score" in str(missing.value)
    # send_email requires email and band; record_decision passes id and approved.
    with pytest.raises(McpToolError) as args:
        mcp_tools(_ir("onboard"), {"credit_check": (server, "score"), "record_decision": (server, "send_email")})
    assert "requires email, band" in str(args.value) and "id, approved" in str(args.value)
    assert _threads() == []


def test_a_server_that_cannot_be_reached_is_reported_at_construction():
    gone = mcp.StdioServerParameters(command=str(FIXTURES / "no_such_server"))
    with pytest.raises(McpToolError, match="could not connect to MCP server"):
        mcp_tools(_ir("onboard"), {"credit_check": (gone, "score"), "record_decision": (gone, "record")})
    assert _threads() == []


def test_local_serves_the_tools_that_are_not_bound(tmp_path):
    calls = []
    server = bureau(calls.append)

    class Underwriter:
        def assess_risk(self, report, amount):
            calls.append(f"assess_risk {report['score']} {amount}")
            return {"approve": True, "band": "LOW", "rationale": f"score {report['score']}"}

    host = mcp_tools(ONBOARDING, {
        "fetch_credit": (server, "lookup_credit"),   # returns a record
        "notify_applicant": (server, "send_email"),
    }, local=Underwriter())
    with host, Runtime(host, trace_dir=str(tmp_path)) as rt:
        out = rt.run({"id": "cust_42", "email": "alice@example.com", "amount": 15000})
    assert out == {"approve": True, "band": "LOW", "rationale": "score 760"}
    assert calls == ["lookup_credit cust_42", "assess_risk 760 15000",
                     "send_email alice@example.com LOW"]


def test_both_directions_a_flow_served_to_mcp_clients_over_remote_tools(tmp_path):
    """An MCP client calls the flow as a tool, and the flow's tools are remote.
    The flow server's read-only hint and its replay both hold over remote tools."""
    anyio = pytest.importorskip("anyio")
    from flowd.contrib.mcp import mcp_server

    calls = []

    async def body(rt):
        async with mcp.Client(mcp_server(rt)) as client:
            listed = {t.name: t for t in (await client.list_tools()).tools}
            run = await client.call_tool("onboard", {"id": "ok", "amount": 9000})
            replay = await client.call_tool(
                "flow_replay", {"execution_id": run.structured_content["execution_id"]}
            )
            return listed, run, replay

    with onboard_host(bureau(calls.append)) as host, Runtime(host, trace_dir=str(tmp_path)) as rt:
        listed, run, replay = anyio.run(body, rt)
    assert listed["onboard"].annotations.read_only_hint is False  # it reaches a mutation
    assert run.structured_content["output"] == {"approved": True, "score": 750}
    assert replay.structured_content["identical"] is True
    assert calls == ["score ok", "record ok True"]


def test_text_only_result_is_read_as_json_and_checked_by_the_runtime(tmp_path):
    server = bureau(lambda line: None)

    def run(remote):
        host = mcp_tools(_ir("onboard"), {"credit_check": (server, remote), "record_decision": (server, "record")})
        with host, Runtime(host, trace_dir=str(tmp_path)) as rt:
            return rt.run({"id": "ok", "amount": 1})

    assert run("score_as_text") == {"approved": True, "score": 750}
    with pytest.raises(FlowdError, match="expected int"):  # the declared type still holds
        run("score_as_word")


def test_close_disconnects_and_stops_the_thread(tmp_path):
    host = onboard_host(bureau(lambda line: None))
    assert len(_threads()) == 1
    host.close()
    host.close()  # closing twice is fine
    assert _threads() == []
    with pytest.raises(McpToolError, match="closed"):
        host.credit_check(id="ok")
    with Runtime(host, trace_dir=str(tmp_path)) as rt:
        with pytest.raises(FlowdError, match="closed"):
            rt.run({"id": "ok", "amount": 1})


def test_over_stdio_with_a_server_in_another_process(tmp_path):
    """A real subprocess server: run, then replay, and read its own call log."""
    log = tmp_path / "calls.log"
    server = mcp.StdioServerParameters(
        command=sys.executable,
        args=[str(FIXTURES / "mcp_remote.py"), str(log)],
        env={**os.environ},
    )
    with onboard_host(server) as host, Runtime(host, trace_dir=str(tmp_path / "t")) as rt:
        out = rt.run({"id": "ok", "amount": 9000})
        original = glob.glob(str(tmp_path / "t" / "onboard" / "exec_*"))[0]
        replayed = rt.replay(original, str(tmp_path / "r"))
    assert out == replayed == {"approved": True, "score": 750}
    assert log.read_text().splitlines() == ["score ok", "record ok True"]
    assert _threads() == []
