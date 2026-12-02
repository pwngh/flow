"""Serve a flow's declared tools from MCP servers.

``flowd.contrib.mcp`` serves a flow *to* MCP clients. This module is the other
direction: the tools a flow declares are served *by* MCP servers, and Flow is
the typed, recorded layer over tools it does not own.

    from flowd import Runtime
    from flowd.contrib.mcp_tools import mcp_tools

    host = mcp_tools("onboarding.ir.json", {
        "fetch_credit":     (bureau, "lookup_credit"),
        "notify_applicant": (mailer, "send_email"),
    }, local=Underwriter())               # serves assess_risk in Python

    with host, Runtime(host, trace_dir="traces") as rt:
        rt.run({"id": "cust_42", "email": "alice@example.com", "amount": 15000})

Each key is a Flow tool. Each value names an MCP server and the tool on it. The
server is anything ``mcp.Client`` accepts: a URL, a ``StdioServerParameters``,
a transport, or a server object in the same process. The host has one method
per Flow tool. A bound method calls the remote tool with the Flow arguments and
returns its structured result, which the runtime checks against the declared
output type and writes to the trace. Replay restores that record, so a remote
mutation is not called again.

Everything is checked when the host is built, before any flow runs:

- every Flow tool is bound, or served by ``local``;
- every remote tool exists, and takes the arguments the Flow tool passes;
- a Flow tool declared ``deterministic`` is bound only to a remote tool that
  says ``readOnlyHint: true``.

Flow tool callbacks are synchronous and the MCP client is async, so the host
runs one event loop on a background thread. Close the host (or use it as a
context manager) to disconnect and stop that thread.

Needs the ``mcp`` SDK, 2.1 or newer (``pip install "flowd[mcp]"``).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import json
import threading
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from .. import FlowdError, load_ir

__all__ = ["mcp_tools", "Remote", "McpToolError"]

_PRIMITIVES = ("string", "int", "float", "bool")


class McpToolError(FlowdError):
    """A binding that cannot be made, or a remote tool call that failed."""


@dataclass(frozen=True)
class Remote:
    """One remote tool: the server it lives on and its name there.

    ``tool`` defaults to the Flow tool's own name. ``assume_read_only`` binds a
    ``deterministic`` Flow tool to a remote tool that does not say
    ``readOnlyHint: true``. Set it only when you know the remote tool has no
    side effects.
    """

    target: Any
    tool: Optional[str] = None
    assume_read_only: bool = False


# -- the background event loop -------------------------------------------------

class _Connections:
    """One event loop on one thread, holding an open client per server.

    Each client is entered and exited by the same task, which the SDK needs.
    Calls arrive from other threads and wait for their result.
    """

    def __init__(self, targets: dict, timeout: Optional[float]):
        self._targets = targets
        self._timeout = timeout
        self._clients: dict = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop: Optional[asyncio.Event] = None
        self._started: concurrent.futures.Future = concurrent.futures.Future()
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="flowd-mcp-tools", daemon=True)
        self._thread.start()
        try:
            self.listings = self._started.result()
        except BaseException:
            self._thread.join()
            raise

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except BaseException as exc:  # reported to the waiting caller, never printed
            if not self._started.done():
                self._started.set_exception(exc)

    async def _main(self) -> None:
        import mcp

        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        async with contextlib.AsyncExitStack() as stack:
            listings = {}
            for key, target in self._targets.items():
                try:
                    client = await stack.enter_async_context(
                        mcp.Client(target, read_timeout_seconds=self._timeout)
                    )
                    tools, cursor = [], None
                    while True:
                        page = await client.list_tools(cursor=cursor)
                        tools.extend(page.tools)
                        cursor = page.next_cursor
                        if cursor is None:
                            break
                except Exception as exc:
                    # Reported here, not raised: the clients already open are
                    # closed by this same task on the way out.
                    cause = _leaf(exc)
                    error = McpToolError(
                        f"could not connect to {_server_name(target)} and list its "
                        f"tools: {type(cause).__name__}: {cause}"
                    )
                    error.__cause__ = exc
                    self._started.set_exception(error)
                    return
                self._clients[key] = client
                listings[key] = {t.name: t for t in tools}
            self._started.set_result(listings)
            await self._stop.wait()

    def call(self, key: Any, tool: str, arguments: dict) -> Any:
        if self._closed:
            raise McpToolError("the MCP tool host is closed")
        if threading.current_thread() is self._thread:
            # Waiting here would block the loop that has to deliver the reply.
            raise McpToolError("a flow cannot run on the MCP tool host's own event loop thread")
        call = self._clients[key].call_tool(tool, arguments)
        try:
            future = asyncio.run_coroutine_threadsafe(call, self._loop)
        except RuntimeError:  # the loop has stopped
            call.close()
            raise McpToolError("the MCP tool host is closed") from None
        try:
            return future.result()
        except concurrent.futures.CancelledError:
            raise McpToolError("the MCP tool host was closed during the call") from None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._loop is not None and self._thread.is_alive():
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join()


def _leaf(exc: BaseException) -> BaseException:
    """The first real error inside the exception groups anyio raises."""
    while getattr(exc, "exceptions", None):
        exc = exc.exceptions[0]
    return exc


# -- checks made once, when the host is built ----------------------------------

def _server_name(target: Any) -> str:
    name = getattr(target, "name", None)
    if isinstance(name, str) and name:
        return f"MCP server '{name}'"
    if isinstance(target, str):
        return f"MCP server {target}"
    command = getattr(target, "command", None)
    if isinstance(command, str):
        return f"MCP server `{command}`"
    return "the MCP server"


def _check(flow_tool: dict, remote: Remote, listed: dict) -> None:
    """Refuse a binding the IR and the server's listing do not agree on."""
    name = flow_tool["name"]
    where = _server_name(remote.target)
    if remote.tool not in listed:
        raise McpToolError(
            f"Flow tool '{name}' is bound to '{remote.tool}', but {where} has no "
            f"such tool. It has: {', '.join(sorted(listed)) or 'none'}."
        )
    tool = listed[remote.tool]

    if flow_tool["effect"]["level"] == "deterministic" and not remote.assume_read_only:
        hint = getattr(tool.annotations, "read_only_hint", None)
        if hint is not True:
            says = "says readOnlyHint is false" if hint is False else "does not say readOnlyHint is true"
            raise McpToolError(
                f"Flow tool '{name}' is declared deterministic, but '{remote.tool}' on "
                f"{where} {says}, so it may have side effects. Declare '{name}' with "
                f"`effect mutation` in the flow, or, if you know the remote tool only "
                f"reads, bind it with Remote(server, '{remote.tool}', assume_read_only=True)."
            )

    schema = tool.input_schema or {}
    passed = [p["name"] for p in flow_tool.get("input", [])]
    missing = [r for r in schema.get("required", []) if r not in passed]
    if missing:
        raise McpToolError(
            f"'{remote.tool}' on {where} requires {', '.join(missing)}, which Flow "
            f"tool '{name}' does not pass. It passes: {', '.join(passed) or 'nothing'}."
        )
    if schema.get("additionalProperties") is False:
        unknown = [p for p in passed if p not in schema.get("properties", {})]
        if unknown:
            raise McpToolError(
                f"Flow tool '{name}' passes {', '.join(unknown)}, which '{remote.tool}' "
                f"on {where} does not accept."
            )


def _value(flow_tool: dict, remote: Remote, result: Any) -> Any:
    """Turn a remote result into the value the Flow tool returns."""
    name, output = flow_tool["name"], flow_tool["output"]
    text = "\n".join(b.text for b in result.content if getattr(b, "type", None) == "text")
    if result.is_error:
        raise McpToolError(
            f"remote tool '{remote.tool}' (Flow tool '{name}') returned an error: "
            f"{text or 'no message'}"
        )
    scalar = output in _PRIMITIVES or output.startswith("[")
    structured = result.structured_content
    if structured is not None:
        # A server can only send an object here, so one that returns a scalar
        # or a list wraps it as {"result": value}. Unwrap it for such a type.
        if scalar and isinstance(structured, dict) and list(structured) == ["result"]:
            return structured["result"]
        return structured
    if output == "string":
        return text
    try:
        return json.loads(text)
    except ValueError:
        raise McpToolError(
            f"remote tool '{remote.tool}' (Flow tool '{name}') returned no structured "
            f"content and its text is not JSON, so it cannot be read as {output}"
        ) from None


# -- the host --------------------------------------------------------------------

class _McpHost:
    """Shared by every host class ``mcp_tools`` builds. Tool methods are added
    per IR, and a Flow tool may be called ``close``, so ``__exit__`` does not
    go through that name."""

    _flowd_mcp: Optional[_Connections] = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        _McpHost.close(self)
        return False

    def close(self):
        """Disconnect from every server and stop the background thread."""
        if self._flowd_mcp is not None:
            self._flowd_mcp.close()


def _remote_method(connections: _Connections, key: Any, flow_tool: dict, remote: Remote):
    def method(self, **arguments):
        try:
            result = connections.call(key, remote.tool, arguments)
        except McpToolError:
            raise
        except Exception as exc:  # a protocol error or a timeout
            cause = _leaf(exc)
            raise McpToolError(
                f"remote tool '{remote.tool}' (Flow tool '{flow_tool['name']}') "
                f"could not be called: {type(cause).__name__}: {cause}"
            ) from exc
        return _value(flow_tool, remote, result)

    method.__name__ = flow_tool["name"]
    method.__doc__ = f"Calls '{remote.tool}' on {_server_name(remote.target)}."
    return method


def _local_method(local: Any, name: str):
    def method(self, **arguments):
        return getattr(local, name)(**arguments)

    method.__name__ = name
    return method


def mcp_tools(ir: Any, bindings: Mapping[str, Any], *, local: Any = None,
              timeout: Optional[float] = 60.0):
    """Build a host whose tools are served by MCP servers.

    ``ir`` is a path to a compiled ``.ir.json``, or the class ``load_ir``
    returned for it. ``bindings`` maps each Flow tool name to a ``Remote``, to
    a ``(server, remote_tool_name)`` pair, or to a server alone when the remote
    tool has the same name. ``local`` is an object whose
    methods serve the Flow tools that are not bound, for example a ``model``
    tool implemented in Python. ``timeout`` is how long to wait for each reply
    from a server, in seconds; ``None`` waits without limit.

    Returns an object to pass to ``Runtime``. It connects on construction and
    raises ``McpToolError`` if a binding fails a check. Close it when done.
    """
    try:
        import mcp  # noqa: F401
    except ImportError as exc:
        raise McpToolError(
            'flowd.contrib.mcp_tools needs the mcp SDK: pip install "flowd[mcp]"'
        ) from exc

    base = ir if isinstance(ir, type) and hasattr(ir, "_flowd_ir") else load_ir(ir)
    declared = {t["name"]: t for t in base._flowd_ir.get("tools", [])}

    unknown = [name for name in bindings if name not in declared]
    if unknown:
        raise McpToolError(
            f"no Flow tool named {', '.join(sorted(unknown))}. "
            f"The flow declares: {', '.join(declared) or 'none'}."
        )
    unbound = [n for n in declared if n not in bindings and not callable(getattr(local, n, None))]
    if unbound:
        raise McpToolError(
            f"Flow tool {', '.join(unbound)} is not bound. Bind it to a remote tool, "
            f"or pass local= an object with a method of that name."
        )

    remotes, targets = {}, {}
    for name, spec in bindings.items():
        if isinstance(spec, Remote):
            remote = spec
        elif isinstance(spec, (tuple, list)):
            remote = Remote(*spec)
        else:
            remote = Remote(spec)
        if remote.tool is None:
            remote = Remote(remote.target, name, remote.assume_read_only)
        # One connection per server: bindings that name the same server share it.
        key = remote.target if isinstance(remote.target, str) else id(remote.target)
        targets[key] = remote.target
        remotes[name] = (key, remote)

    connections = _Connections(targets, timeout)
    try:
        for name, (key, remote) in remotes.items():
            _check(declared[name], remote, connections.listings[key])
    except BaseException:
        connections.close()
        raise

    methods: dict = {"_flowd_mcp": connections}
    for name, flow_tool in declared.items():
        if name in remotes:
            key, remote = remotes[name]
            methods[name] = _remote_method(connections, key, flow_tool, remote)
        else:
            methods[name] = _local_method(local, name)
    return type(f"Mcp{base.__name__}", (_McpHost, base), methods)()
