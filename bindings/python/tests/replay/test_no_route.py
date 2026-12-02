"""Replay has no route to any tool: nothing in flowd.replay can start a
process, open a socket or speak MCP, and a replay run touches neither."""

import ast
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from fake_model import FakeModel  # noqa: E402
from sessions import Sim, body, sse, text, tool_result, tool_use, user  # noqa: E402

import flowd  # noqa: E402
import pytest  # noqa: E402

from flowd.replay.loop import replay  # noqa: E402

PKG = Path(flowd.__file__).parent
# Modules that reach a tool, a process or the network.
FORBIDDEN = ("os.system", "os.popen", "os.fork", "os.forkpty", "os.posix_spawn", "os.posix_spawnp", "os.exec",
             "os.spawn", "os.startfile", "subprocess", "socket", "http", "urllib", "httpx", "httpx2", "requests", "aiohttp", "mcp",
             "multiprocessing", "asyncio", "ssl", "ftplib", "smtplib", "telnetlib", "pty", "shutil",
             "webbrowser", "ctypes", "cffi", "flowd._flowd", "flowd.contrib", "flowd.proxy", "flowd.gateway")
MODEL_SDK = {"anthropic"}  # allowed, and only in flowd/replay/model.py


# os functions that start a process.
OS_LAUNCH = {"system", "popen", "fork", "forkpty", "posix_spawn", "posix_spawnp", "execl", "execle", "execlp",
             "execlpe", "execv", "execve", "execvp", "execvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv",
             "spawnve", "spawnvp", "spawnvpe", "startfile"}


def _load_time(nodes):
    """Statements Python runs when a module loads: module level, including
    inside if, try and with blocks, but not inside function or class bodies."""
    for node in nodes:
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # The body runs when called; decorators, defaults and annotations
            # run when the def does. (A class body runs at load.)
            a = node.args
            for expr in [*node.decorator_list, *a.defaults, *a.kw_defaults, node.returns,
                         *[x.annotation for x in a.posonlyargs + a.args + a.kwonlyargs],
                         a.vararg and a.vararg.annotation, a.kwarg and a.kwarg.annotation]:
                if expr is not None:
                    yield from ast.walk(expr)
            continue
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.stmt) or isinstance(child, ast.excepthandler):
                yield from _load_time([child])
            else:
                yield from ast.walk(child)


def _imports(path: Path, top_level_only: bool = False) -> set[str]:
    tree = ast.parse(path.read_text())
    names = set()
    # Every name the os module is bound to here (import os, import os as x),
    # and every launch function imported from it by name.
    os_names = {"os"} | {a.asname for n in ast.walk(tree) if isinstance(n, ast.Import)
                         for a in n.names if a.name == "os" and a.asname}
    for node in (_load_time(tree.body) if top_level_only else ast.walk(tree)):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in os_names \
                and node.attr in OS_LAUNCH:
            names.add(f"os.{node.attr}")
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:  # relative: resolve against the module's package
                pkg = path.relative_to(PKG.parent).with_suffix("").parts[:-node.level]
                base = ".".join(pkg + ((base,) if base else ()))
            names.add(base)
            names |= {f"{base}.{a.name}" for a in node.names}
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "__import__":
            names.add("__import__")
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                names.add(node.args[0].value)
    return names


def _module_file(name: str) -> Path | None:
    parts = name.split(".")
    for n in range(len(parts), 0, -1):
        p = PKG.parent.joinpath(*parts[:n])
        if p.with_suffix(".py").is_file():
            return p.with_suffix(".py")
        if (p / "__init__.py").is_file():
            return p / "__init__.py"
    return None


def test_no_route_to_tools():
    # Every module flowd.replay imports, all the way down; and the package
    # __init__ files Python runs on the way (their imports at load time; a
    # function they never call from replay is not a route).
    seen, todo = set(), [(p, False) for p in (PKG / "replay").glob("*.py")]
    found = {}
    while todo:
        path, top_only = todo.pop()
        if (path, top_only) in seen or (path, False) in seen:
            continue
        seen.add((path, top_only))
        for parent in path.relative_to(PKG.parent).parents:
            init = PKG.parent / parent / "__init__.py"
            if parent.parts and init.is_file() and init != path:
                todo.append((init, True))
        for name in _imports(path, top_only):
            if name == "__import__":
                found.setdefault(str(path), set()).add(name)
            top = name.split(".")[0]
            if any(name == f or name.startswith(f + ".") or (f in ("os.exec", "os.spawn") and name.startswith(f))
                   for f in FORBIDDEN):
                found.setdefault(str(path.relative_to(PKG.parent)), set()).add(name)
            if top in MODEL_SDK and path != PKG / "replay" / "model.py":
                found.setdefault(str(path.relative_to(PKG.parent)), set()).add(name)
            if top == "flowd":
                target = _module_file(name)
                if target is not None:
                    todo.append((target, False))
    assert found == {}, found
    walked = {p for p, _ in seen}
    assert {PKG / "replay" / "loop.py", PKG / "session" / "jcs.py", PKG / "__init__.py"} <= walked


def _guard(monkeypatch, allowed=None):
    """Refuse every socket connection (but to ``allowed``) and every process
    start. Returns the list of what was tried."""
    tried = []
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def checked(real):
        def connect(self, address):
            if allowed is None or tuple(address[:2]) != allowed:
                tried.append(address)
                raise AssertionError(f"replay connected to {address}")
            return real(self, address)
        return connect

    def refuse(*args, **kwargs):
        tried.append(args)
        raise AssertionError("replay tried to start a process")

    monkeypatch.setattr(socket.socket, "connect", checked(real_connect))
    monkeypatch.setattr(socket.socket, "connect_ex", checked(real_connect_ex))
    monkeypatch.setattr(subprocess, "Popen", refuse)
    for name in ("system", "popen", "posix_spawn", "posix_spawnp", "execv", "execve", "fork"):
        monkeypatch.setattr(os, name, refuse)
    return tried


def test_a_replay_opens_no_socket_and_starts_no_process(tmp_path, monkeypatch):
    sim = Sim(tmp_path)
    call = tool_use("toolu_1", "lookup_employee", {"id": "E-17"})
    sim.call(body([user("Is E-17 on leave?")]), sse([call], "tool_use"))
    sim.call(body([user("Is E-17 on leave?"), {"role": "assistant", "content": [call]},
                   {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]), sse([text("Yes.")]))
    sim.seal()
    (chain,) = sim.derive().chains

    touched = _guard(monkeypatch)
    model = FakeModel([[{"type": "tool_use", "name": "lookup_employee", "input": {"id": "E-17"}}],
                       [text("Yes.")]])
    assert replay(chain, model).status == "matched"
    assert touched == []


def _chain(tmp_path):
    sim = Sim(tmp_path)
    call = tool_use("toolu_1", "lookup_employee", {"id": "E-17"})
    sim.call(body([user("Is E-17 on leave?")]), sse([call], "tool_use"))
    sim.call(body([user("Is E-17 on leave?"), {"role": "assistant", "content": [call]},
                   {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]), sse([text("Yes.")]))
    sim.seal()
    (chain,) = sim.derive().chains
    return chain


def _json_answer(content, stop):
    data = {"id": "msg_syn", "type": "message", "role": "assistant", "model": "claude-sonnet-4-5",
            "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5}}
    return {"status": 200, "headers": [(b"content-type", b"application/json")], "body": json.dumps(data).encode()}


def test_the_model_sdk_connects_only_to_the_model_endpoint(tmp_path, monkeypatch):
    pytest.importorskip("anthropic")
    pytest.importorskip("uvicorn")
    from fake_anthropic import FakeAnthropic, serve

    from flowd.replay.model import AnthropicModel

    chain = _chain(tmp_path)
    upstream = FakeAnthropic([
        _json_answer([{"type": "tool_use", "id": "toolu_c1", "name": "lookup_employee", "input": {"id": "E-17"}}],
                     "tool_use"),
        _json_answer([{"type": "text", "text": "Yes."}], "end_turn"),
    ])
    with serve(upstream) as up:
        elsewhere = _guard(monkeypatch, allowed=("127.0.0.1", up.port))
        out = replay(chain, AnthropicModel(api_key="synthetic-key", base_url=up.url))
    assert out.status == "matched" and elsewhere == []
    assert [r["target"] for r in upstream.seen] == ["/v1/messages", "/v1/messages"]


def test_a_redirect_is_not_followed(tmp_path):
    pytest.importorskip("anthropic")
    pytest.importorskip("uvicorn")
    from fake_anthropic import FakeAnthropic, serve

    from flowd.replay.model import AnthropicModel

    other = FakeAnthropic()
    with serve(other) as elsewhere:
        redirect = FakeAnthropic([{"status": 307, "headers": [(b"location", f"{elsewhere.url}/v1/messages".encode())],
                                   "body": b""}])
        with serve(redirect) as up:
            out = replay(_chain(tmp_path), AnthropicModel(api_key="synthetic-key", base_url=up.url))
    assert out.status == "stopped" and other.seen == []
