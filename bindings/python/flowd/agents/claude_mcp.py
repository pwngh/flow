"""``flow agent on claude --mcp``: front Claude Code's stdio MCP servers with
Flow's proxy (``flowd.proxy.stdio``), which keeps a view-only record of what
each server was asked and answered.

The servers are read from where Claude Code keeps them: user scope and local
scope (this folder) in ``~/.claude.json``, project scope in ``.mcp.json`` here.
Every change goes through ``claude mcp remove`` and ``claude mcp add-json``:

- A stdio entry keeps its keys; ``command`` becomes Flow's Python (absolute
  path) and ``args`` becomes ``-m flowd.proxy.stdio --server <name> --
  <command> <args>...``.
- A project server gets a local-scope entry of the same name, which Claude
  Code prefers, so the committed ``.mcp.json`` is never written. Only project
  servers Claude Code has approved are changed.
- Only the entry Claude Code uses here for a name is changed: local, then
  project, then user.
- HTTP and SSE servers are left alone and listed. Servers from managed
  settings, plugins and claude.ai connectors are not in these files and are
  not changed.

``off`` puts each entry back only if it still equals what Flow wrote;
otherwise it shows the difference and changes nothing.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .claude import AgentError, _lock, _private_write, state_dir

PROXY_MODULE = "flowd.proxy.stdio"


def _claude_json() -> Path:
    return Path.home() / ".claude.json"


def _project() -> str:
    return os.getcwd()


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise AgentError(f"{path} is not valid JSON ({exc}); nothing was changed") from None
    return value if isinstance(value, dict) else {}


def servers(project: str, with_project: bool = True) -> dict[str, dict]:
    """``{scope: {name: entry}}`` for user, local (this project) and project."""
    home = _read_json(_claude_json())
    local = (home.get("projects") or {}).get(project) or {}
    return {
        "user": dict(home.get("mcpServers") or {}),
        "local": dict(local.get("mcpServers") or {}),
        "project": dict(_read_json(Path(project) / ".mcp.json").get("mcpServers") or {})
        if with_project else {},
    }


def _approved(project: str) -> tuple[bool, set[str], set[str]]:
    """Claude Code's approval of this folder's ``.mcp.json`` servers: all, the
    enabled names, the disabled names. ``enableAllProjectMcpServers`` is taken
    from the first of these that sets it: the project's local settings, its
    shared settings, its entry in ``~/.claude.json``, the user's settings."""
    sources = [_read_json(Path(project) / ".claude" / "settings.local.json"),
               _read_json(Path(project) / ".claude" / "settings.json"),
               (_read_json(_claude_json()).get("projects") or {}).get(project) or {},
               _read_json(Path.home() / ".claude" / "settings.json")]
    every = next((src["enableAllProjectMcpServers"] is True for src in sources
                  if "enableAllProjectMcpServers" in src), False)
    enabled = {n for src in sources for n in src.get("enabledMcpjsonServers") or [] if isinstance(n, str)}
    disabled = {n for src in sources for n in src.get("disabledMcpjsonServers") or [] if isinstance(n, str)}
    return every, enabled, disabled


def _is_stdio(entry: dict) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("command"), str) \
        and entry.get("type", "stdio") == "stdio"


def _is_proxied(entry: dict) -> bool:
    args = entry.get("args") or []
    return len(args) >= 2 and args[:2] == ["-m", PROXY_MODULE]


def proxied(name: str, entry: dict) -> dict:
    """The same entry, with the server started behind Flow's proxy."""
    new = dict(entry)
    new["command"] = sys.executable
    new["args"] = ["-m", PROXY_MODULE, "--server", name, "--",
                   entry["command"], *[str(a) for a in entry.get("args") or []]]
    if os.environ.get("FLOW_HOME"):  # the proxy must find the same recorder
        new["env"] = {**(entry.get("env") or {}), "FLOW_HOME": os.environ["FLOW_HOME"]}
    return new


def _claude(project: str, *args: str) -> None:
    exe = shutil.which("claude")
    if exe is None:
        raise AgentError("the claude command was not found on PATH")
    # Local scope belongs to the folder claude runs in.
    out = subprocess.run([exe, "mcp", *args], cwd=project, capture_output=True, text=True)
    if out.returncode != 0:
        raise AgentError(f"claude mcp {args[0]} {args[1]} failed: {(out.stderr or out.stdout).strip()}")


def _state_file() -> Path:
    return state_dir() / "mcp.json"


def on() -> str:
    """Put every stdio MCP server Claude Code sees from here behind the proxy."""
    project = _project()
    with _lock():
        if _state_file().exists():
            return "MCP servers already go through Flow's proxy; run `flow agent off claude` first"
        found = servers(project)
        approval = None  # read only when a project server needs it
        # The entry Claude Code uses here for each name: local, then project, then user.
        used: dict[str, tuple[str, dict]] = {}
        for scope in ("user", "project", "local"):
            for name, entry in found[scope].items():
                used[name] = (scope, entry)
        changes, skipped = [], []
        for name, (scope, entry) in sorted(used.items()):
            if not _is_stdio(entry):
                skipped.append(f"{name} ({scope}, {entry.get('type', 'not stdio') if isinstance(entry, dict) else 'unreadable'})")
            elif _is_proxied(entry):
                continue
            elif scope == "project":
                approval = approval or _approved(project)
                every, enabled, disabled = approval
                if name in disabled or not (every or name in enabled):
                    skipped.append(f"{name} (project, not approved in Claude Code)")
                    continue
                changes.append({"name": name, "scope": "local", "original": None,
                                "written": proxied(name, entry), "from": "project"})
            else:
                changes.append({"name": name, "scope": scope, "original": entry,
                                "written": proxied(name, entry)})
        done = []
        try:
            for c in changes:
                if c["original"] is not None:
                    _claude(project, "remove", c["name"], "--scope", c["scope"])
                done.append(c)
                _claude(project, "add-json", c["name"], json.dumps(c["written"]), "--scope", c["scope"])
        except AgentError:
            _undo(project, done)
            raise
        if changes:
            _private_write(_state_file(), json.dumps(
                {"project": project, "changes": changes}, indent=2).encode())
    lines = [f"MCP: {len(changes)} stdio server{'' if len(changes) == 1 else 's'} now go through Flow's proxy"]
    lines += [f"  {c['name']} ({c.get('from', c['scope'])})" for c in changes]
    if skipped:
        lines.append("left alone: " + ", ".join(skipped))
    lines.append("servers from managed settings, plugins and claude.ai connectors are not changed")
    return "\n".join(lines)


def _undo(project: str, changes: list[dict]) -> None:
    for c in reversed(changes):
        if c["name"] in servers(project, with_project=False)[c["scope"]]:
            _claude(project, "remove", c["name"], "--scope", c["scope"])
        if c["original"] is not None:
            _claude(project, "add-json", c["name"], json.dumps(c["original"]), "--scope", c["scope"])


def off() -> str:
    """Put back each entry Flow wrote, if none was edited since."""
    with _lock():
        if not _state_file().exists():
            return ""
        state = json.loads(_state_file().read_text())
        found = servers(state["project"], with_project=False)
        edited = []
        for c in state["changes"]:
            now = found[c["scope"]].get(c["name"])
            if now != c["written"]:
                a = json.dumps(c["written"], indent=2, sort_keys=True).splitlines(keepends=True)
                b = json.dumps(now, indent=2, sort_keys=True).splitlines(keepends=True)
                edited.append("".join(difflib.unified_diff(
                    a, b, f"{c['name']} as Flow wrote it", f"{c['name']} now ({c['scope']} scope)")))
        if edited:
            raise AgentError("these MCP entries changed since `flow agent on claude --mcp`, so nothing "
                             "was restored:\n" + "\n".join(edited)
                             + "Put each entry back as Flow wrote it (shown first above), then run this again")
        _undo(state["project"], state["changes"])
        _state_file().unlink()
    return f"MCP: {len(state['changes'])} server entries restored"
