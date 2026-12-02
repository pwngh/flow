"""Serve a Flow program to MCP clients.

Every flow in the IR becomes one MCP tool. Nothing about the tool is written
by hand: its input schema comes from the flow's declared input type, its output
schema from the declared output type, and its ``readOnlyHint`` from the effect
levels of the tools the flow calls. A flow that reaches a ``mutation`` is
advertised as a write; every other flow is advertised as read-only.

    from flowd import Runtime
    from flowd.contrib.mcp import mcp_server

    rt = Runtime(Host(), trace_dir="traces")
    server = mcp_server(rt)             # an mcp.server.Server

or, from a shell, over stdio:

    python -m flowd.contrib.mcp --host app:Host

Each call is an ordinary Flow run, so it writes a trace. Three more tools let
the client read that record back: ``flow_trace`` returns the recorded inputs
and output of every step, ``flow_replay`` re-executes a recorded run (never
re-invoking a mutation) and reports what changed, and ``flow_resume`` hands a
decision to a suspended run. Every id and token a client sends is matched
against the runtime's own format before it is used to build a path.

Needs the ``mcp`` SDK, 2.1 or newer (``pip install "flowd[mcp]"``).
``flow_tools`` and ``flow_effects`` are pure and need only the IR.
"""

from __future__ import annotations

import argparse
import importlib
import json
import re
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from .. import FlowdError, Runtime, Suspension, diff_traces, open_trace
from ..schema import _normalize_ir, json_schema_for

__all__ = ["flow_effects", "flow_tools", "mcp_server", "main"]

RESERVED = ("flow_trace", "flow_replay", "flow_resume")
_REPLAYS = "_replays"  # replay records live beside the flows' own, under the trace root

# Execution ids name a directory under the trace root. They arrive from the
# client, so they are matched against the runtime's own format before use.
_EXEC_ID = re.compile(r"\Aexec_[0-9A-Za-z_]{1,64}\Z")

_EXEC_ID_SCHEMA = {"type": "string", "pattern": r"^exec_[0-9A-Za-z_]{1,64}$"}

# The runtime's suspension token is the path of a file under the trace root.
# The client is given ``<flow>/<execution id>/<suspension id>`` instead, and
# the path is rebuilt from the trace root when the token comes back.
_TOKEN = re.compile(r"\A([A-Za-z_][A-Za-z0-9_]*)/(exec_[0-9A-Za-z_]{1,64})/([0-9A-Za-z_]{1,64})\Z")

_READ_LEVELS = ("pure", "deterministic", "model")


# -- what the IR says about each flow ----------------------------------------

def flow_effects(ir: Any, flow: str) -> list[dict]:
    """Return the tools ``flow`` can reach, in first-call order, each as
    ``{"tool", "level"}`` plus ``"model"`` for a model tool. Calls into other
    flows are followed, so a flow inherits the effects of its subflows."""
    doc = _normalize_ir(ir)
    tools = {t["name"]: t for t in doc.get("tools", [])}
    flows = {f["name"]: f for f in doc.get("flows", [])}
    if flow not in flows:
        raise KeyError(flow)

    found: dict[str, dict] = {}
    visited: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        kind = node.get("kind")
        if kind == "call":
            name = node.get("tool")
            if name not in found:
                # A tool the IR does not declare is treated as a mutation.
                effect = tools.get(name, {}).get("effect", {})
                entry = {"tool": name, "level": effect.get("level", "mutation")}
                if effect.get("model"):
                    entry["model"] = effect["model"]
                found[name] = entry
        elif kind == "subflow_call":
            name = node.get("flow")
            if name in flows and name not in visited:
                visited.add(name)
                walk(flows[name])
        for value in node.values():
            walk(value)

    visited.add(flow)
    walk(flows[flow])
    return list(found.values())


def _input_schema(doc: dict, flow: dict) -> tuple[dict, bool]:
    """The tool's ``inputSchema`` and whether the flow input was wrapped.

    MCP arguments are always an object. A flow with named parameters takes
    one argument per parameter. A flow with the implicit ``it`` takes the
    arguments as that record when ``it`` is a record; any other type is
    carried in a single ``input`` property.
    """
    params = flow["params"]
    if not any(p.get("implicit") for p in params):
        props = {p["name"]: json_schema_for(doc, p["type"]) for p in params}
        return {
            "type": "object",
            "properties": props,
            "required": list(props),
            "additionalProperties": False,
        }, False
    schema = json_schema_for(doc, params[0]["type"])
    if schema.get("type") == "object" and "properties" in schema:
        return schema, False
    return {
        "type": "object",
        "properties": {"input": schema},
        "required": ["input"],
        "additionalProperties": False,
    }, True


def _result_schema(output: Optional[dict]) -> dict:
    props: dict[str, Any] = {
        "status": {"enum": ["complete", "suspended"]},
        "execution_id": _EXEC_ID_SCHEMA,
        "token": {"type": "string"},
    }
    if output is not None:
        props["output"] = output
    return {"type": "object", "properties": props, "required": ["status"]}


def flow_tools(ir: Any) -> list[dict]:
    """Describe the MCP tools an IR yields: one per flow, then the three
    record-keeping tools. Each entry has ``name``, ``description``,
    ``input_schema``, ``output_schema`` and ``read_only``; flow entries also
    carry ``flow``, ``wrapped`` and ``effects``. ``read_only`` is true only
    when every tool the flow can reach is pure, deterministic or a model."""
    doc = _normalize_ir(ir)
    out = []
    for flow in doc.get("flows", []):
        name = flow["name"]
        if name in RESERVED:
            raise FlowdError(f"flow {name!r} collides with a built-in MCP tool name")
        effects = flow_effects(doc, name)
        schema, wrapped = _input_schema(doc, flow)
        steps = ", ".join(
            f"{e['tool']} ({e['level']}" + (f" {e['model']}" if "model" in e else "") + ")"
            for e in effects
        ) or "none"
        out.append({
            "name": name,
            "flow": name,
            "wrapped": wrapped,
            "effects": effects,
            # Any level this module does not know is treated as a write.
            "read_only": all(e["level"] in _READ_LEVELS for e in effects),
            "description": (
                f"Run the Flow program {name!r}. Tools it calls: {steps}. "
                "The run is recorded; pass the returned execution_id to flow_trace."
            ),
            "input_schema": schema,
            "output_schema": _result_schema(json_schema_for(doc, flow.get("output", "string"))),
        })

    flow_names = [f["name"] for f in doc.get("flows", [])]
    flow_prop = {"enum": flow_names}
    out.append({
        "name": "flow_trace",
        "read_only": True,
        "description": "Read a recorded run: status, hashes, and the inputs and output of every step.",
        "input_schema": {
            "type": "object",
            "properties": {"execution_id": _EXEC_ID_SCHEMA, "flow": flow_prop},
            "required": ["execution_id"],
            "additionalProperties": False,
        },
        "output_schema": {"type": "object"},
    })
    out.append({
        "name": "flow_replay",
        "read_only": True,
        "description": (
            "Re-execute a recorded run and report which steps changed. Without "
            "'model' every step is restored from the record. With 'model' only "
            "the model steps run again, on their recorded inputs. A mutation is "
            "never invoked again."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "execution_id": _EXEC_ID_SCHEMA,
                "flow": flow_prop,
                "model": {"type": "string"},
            },
            "required": ["execution_id"],
            "additionalProperties": False,
        },
        "output_schema": {"type": "object"},
    })
    out.append({
        "name": "flow_resume",
        "read_only": False,
        "description": "Hand a decision to a suspended run. Writes a new record; the suspended one is kept.",
        "input_schema": {
            "type": "object",
            "properties": {
                "token": {"type": "string", "pattern": r"^[A-Za-z_][A-Za-z0-9_]*/exec_[0-9A-Za-z_]{1,64}/[0-9A-Za-z_]{1,64}$"},
                "decision": {},
            },
            "required": ["token", "decision"],
            "additionalProperties": False,
        },
        "output_schema": _result_schema(None),
    })
    return out


# -- the server --------------------------------------------------------------

class _Service:
    """Runs tool calls against one Runtime. libflowd is not reentrant per
    handle, so every call into the runtime holds ``_lock``. Use one server per
    Runtime: two servers on one Runtime would each hold their own lock."""

    def __init__(self, runtime: Runtime):
        self.rt = runtime
        self.ir = runtime._ir
        self.root = Path(runtime._trace_dir)
        self.flows = [f["name"] for f in self.ir.get("flows", [])]
        if _REPLAYS in self.flows:
            raise FlowdError(f"flow name {_REPLAYS!r} is reserved for replay records")
        tools = flow_tools(self.ir)
        if runtime._impl is None:
            # A tool-less runtime (Runtime.open) can read and replay records
            # but cannot run or resume a flow, so it advertises neither.
            tools = [t for t in tools if t["name"] in ("flow_trace", "flow_replay")]
        self.tools = {t["name"]: t for t in tools}
        self._lock = threading.Lock()

    # trace directories ------------------------------------------------------

    def _executions(self, flow: str) -> set[str]:
        d = self.root / flow
        return {p.name for p in d.iterdir() if p.is_dir()} if d.is_dir() else set()

    def _trace_dir(self, execution_id: Any, flow: Optional[str]) -> Path:
        if not isinstance(execution_id, str) or not _EXEC_ID.match(execution_id):
            raise ValueError("execution_id is not a Flow execution id")
        if flow is not None and flow not in self.flows:
            raise ValueError(f"unknown flow {flow!r}")
        for name in ([flow] if flow else self.flows):
            candidate = self.root / name / execution_id
            if (candidate / "manifest.json").is_file():
                return candidate
        raise ValueError(f"no recorded run {execution_id}")

    # suspension tokens ------------------------------------------------------

    def _public_token(self, token: str) -> tuple[str, str]:
        """Turn the runtime's token (a path) into the client's, and return it
        with the execution id of the suspended run."""
        path = Path(token)
        flow, execution_id = path.parent.parent.parent.name, path.parent.parent.name
        public = f"{flow}/{execution_id}/{path.stem}"
        if path.parent.name != "suspensions" or path.suffix != ".json" or not _TOKEN.match(public):
            raise FlowdError("the runtime returned a suspension token in an unknown layout")
        return public, execution_id

    def _runtime_token(self, token: Any) -> tuple[str, str]:
        """Check a client's token and rebuild the path the runtime expects.
        Nothing from the client is used as a path until it has matched."""
        match = _TOKEN.match(token) if isinstance(token, str) else None
        if not match or match[1] not in self.flows:
            raise ValueError("token is not a suspension token from this server")
        flow, execution_id, suspension = match.groups()
        path = self.root / flow / execution_id / "suspensions" / f"{suspension}.json"
        if not path.is_file():
            raise ValueError("no suspended run for this token")
        return str(path), flow

    # calls ------------------------------------------------------------------

    def call(self, name: str, args: dict) -> dict:
        if name == "flow_trace":
            return self.trace(args.get("execution_id"), args.get("flow"))
        if name == "flow_replay":
            return self.replay(args.get("execution_id"), args.get("flow"), args.get("model"))
        if name == "flow_resume":
            if set(args) != {"token", "decision"}:
                raise ValueError("flow_resume takes exactly 'token' and 'decision'")
            return self.resume(args["token"], args["decision"])
        return self.run(self.tools[name], args)

    def _settle(self, flow: str, before: set[str], result: Any) -> dict:
        if isinstance(result, Suspension):
            token, execution_id = self._public_token(result.token)
            return {"status": "suspended", "token": token, "execution_id": execution_id}
        out: dict[str, Any] = {"status": "complete", "output": result}
        # The runtime does not say which record it wrote, so it is found by
        # what appeared. If another process wrote to the same trace root in
        # the meantime the id is left out rather than guessed.
        new = self._executions(flow) - before
        if len(new) == 1:
            out["execution_id"] = new.pop()
        return out

    def run(self, tool: dict, args: dict) -> dict:
        if tool["wrapped"]:
            if set(args) != {"input"}:
                raise ValueError("expected exactly one argument, 'input'")
            value = args["input"]
        else:
            unknown = set(args) - set(tool["input_schema"]["properties"])
            if unknown:
                raise ValueError(f"unknown argument(s): {', '.join(sorted(unknown))}")
            value = args
        flow = tool["flow"]
        with self._lock:
            before = self._executions(flow)
            return self._settle(flow, before, self.rt.run(value, flow=flow))

    def resume(self, token: Any, decision: Any) -> dict:
        path, flow = self._runtime_token(token)
        with self._lock:
            before = self._executions(flow)
            return self._settle(flow, before, self.rt.resume(path, decision))

    def trace(self, execution_id: Any, flow: Optional[str]) -> dict:
        t = open_trace(self._trace_dir(execution_id, flow))
        return {
            "execution_id": t.execution_id,
            "flow": t.flow,
            "status": t.status,
            "ir_hash": t.ir_hash,
            "input_hash": t.input_hash,
            "output_hash": t.output_hash,
            "elapsed_ms": t.elapsed_ms,
            "budget": t.budget,
            "nodes": [_node(n) for n in t.nodes],
        }

    def replay(self, execution_id: Any, flow: Optional[str], model: Any) -> dict:
        if model is not None and (not isinstance(model, str) or not model):
            raise ValueError("model must be a non-empty string")
        original = self._trace_dir(execution_id, flow)
        flow = original.parent.name
        # Each replay gets a directory of its own, so its record is the only
        # one there whatever else is writing to the trace root.
        root = self.root / _REPLAYS / uuid.uuid4().hex
        with self._lock:
            output = self.rt.replay(str(original), str(root), model=model, flow=flow)
        records = [p for p in (root / flow).iterdir() if p.is_dir()]
        if len(records) != 1:
            raise FlowdError("replay did not write exactly one record")
        diff = diff_traces(original, records[0])
        return {
            "output": output,
            "replayed_from": execution_id,
            "model": model,
            "identical": not diff,
            "output_changed": diff.output_changed,
            "changes": [
                {
                    "node": c.node_id,
                    "kind": c.node_kind,
                    "output_before": c.output_before,
                    "output_after": c.output_after,
                    "model_before": c.model_before,
                    "model_after": c.model_after,
                }
                for c in diff.changes
            ],
        }


def _node(n: Any) -> dict:
    out = {
        "node": n.node_id,
        "kind": n.node_kind,
        "effect": n.effect_level,
        "invocations": [{"inputs": i.inputs, "output": i.output} for i in n.invocations],
    }
    for key in ("tool", "provider", "model", "model_version"):
        if getattr(n, key):
            out[key] = getattr(n, key)
    if n.tokens_in or n.tokens_out:
        out["tokens_in"], out["tokens_out"] = n.tokens_in, n.tokens_out
    if n.errors is not None:
        out["errors"] = n.errors
    return out


def mcp_server(runtime: Runtime, *, name: Optional[str] = None, version: str = "0.1.0"):
    """Return an ``mcp.server.Server`` that serves every flow of ``runtime``.

    Configure the Runtime first (providers, redactor); the server only calls
    it. The caller keeps ownership and closes it. Use one server per Runtime,
    and give each server process its own trace directory. Tool calls run on a
    worker thread, so a host must not rely on thread-bound state.
    """
    import anyio
    import mcp_types as types
    from mcp.server import Server
    from mcp.shared.exceptions import MCPError

    service = _Service(runtime)
    flows = service.flows
    listing = [
        types.Tool(
            name=t["name"],
            description=t["description"],
            input_schema=t["input_schema"],
            output_schema=t["output_schema"],
            annotations=types.ToolAnnotations(read_only_hint=t["read_only"]),
        )
        for t in service.tools.values()
    ]

    async def on_list_tools(ctx, params):
        return types.ListToolsResult(tools=listing)

    async def on_call_tool(ctx, params):
        if params.name not in service.tools:
            raise MCPError(types.INVALID_PARAMS, f"unknown tool {params.name!r}")
        args = params.arguments or {}
        try:
            # The runtime is synchronous C; keep it off the event loop.
            result = await anyio.to_thread.run_sync(service.call, params.name, args)
        except (FlowdError, ValueError, FileNotFoundError) as exc:
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=str(exc))],
                is_error=True,
            )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(result, sort_keys=True))],
            structured_content=result,
        )

    return Server(
        name or ("flow-" + "-".join(flows) if flows else "flow"),
        version=version,
        instructions=(
            "Each tool named after a flow runs that Flow program and records "
            "every step. Use flow_trace to read a record and flow_replay to "
            "re-execute one."
        ),
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


# -- command line ------------------------------------------------------------

def _load_host(spec: str) -> Any:
    module, _, attr = spec.partition(":")  # shape already checked by main()
    return getattr(importlib.import_module(module), attr)()


def main(argv: Optional[list[str]] = None) -> None:
    import anyio
    from mcp.server.stdio import stdio_server

    ap = argparse.ArgumentParser(
        prog="python -m flowd.contrib.mcp",
        description="Serve a compiled Flow program to MCP clients over stdio.",
    )
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--host", metavar="MODULE:CLASS",
                     help="a load_ir() subclass implementing the flow's tools")
    src.add_argument("--ir", metavar="PATH",
                     help="a compiled .ir.json; serves recorded runs only "
                     "(flow_trace, flow_replay)")
    ap.add_argument("--trace-dir", default="traces")
    ap.add_argument("--name", default=None, help="server name shown to the client")
    ns = ap.parse_args(argv)
    if ns.host and not re.fullmatch(r"[\w.]+:\w+", ns.host):
        ap.error("--host takes MODULE:CLASS, for example app:Host")

    async def serve() -> None:
        async with stdio_server() as (read, write):
            # While this block runs the SDK points fd 1 at stderr, so a host
            # that prints, at import or inside a tool, cannot corrupt the
            # protocol stream. That is why the host is loaded in here. Python
            # block-buffers a piped stdout, though, and anything still buffered
            # when fd 1 is handed back would be flushed onto the wire at exit.
            # Write line by line, and drain before leaving the block.
            sys.stdout.reconfigure(line_buffering=True)
            if ns.host:
                runtime = Runtime(_load_host(ns.host), trace_dir=ns.trace_dir)
            else:
                runtime = Runtime.open(ns.ir, trace_dir=ns.trace_dir)
            try:
                server = mcp_server(runtime, name=ns.name)
                await server.run(read, write, server.create_initialization_options())
            finally:
                runtime.close()
                sys.stdout.flush()

    anyio.run(serve)


if __name__ == "__main__":
    main()
