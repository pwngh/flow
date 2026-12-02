"""``flow agent on claude --mcp``, in a temporary HOME with a fake ``claude``
command. Claude Code's real files and command are never touched."""

import json
import os
import sys
from pathlib import Path

import pytest

from flowd.agents import claude, claude_mcp

FAKE = Path(__file__).resolve().parents[1] / "fixtures" / "fake_claude.py"

PROJECT_MCP = {"mcpServers": {
    "hr": {"command": "node", "args": ["hr-server.js"], "env": {"HR_MODE": "synthetic"}},
    "web": {"type": "http", "url": "https://mcp.example.test/mcp"},
}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = tmp_path / "project"
    bin_dir = tmp_path / "bin"
    for d in (home, project, bin_dir):
        d.mkdir()
    (bin_dir / "claude").symlink_to(FAKE)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("FLOW_HOME", raising=False)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "claude.log"))
    monkeypatch.chdir(project)
    project_path = os.getcwd()
    (project / ".mcp.json").write_text(json.dumps(PROJECT_MCP, indent=2))
    (home / ".claude.json").write_text(json.dumps({
        "mcpServers": {"jira": {"command": "jira-mcp", "args": ["--stdio"]}},
        "projects": {project_path: {"mcpServers": {"slack": {"type": "stdio", "command": "slack-mcp"}},
                                    "enabledMcpjsonServers": ["hr"]}},
        "numStartups": 3,
    }, indent=2))
    return home, project, project_path, tmp_path / "claude.log"


def _claude_json(home):
    return json.loads((home / ".claude.json").read_text())


def _proxy_args(name, *server):
    return ["-m", "flowd.proxy.stdio", "--server", name, "--", *server]


def test_mcp_json_never_written(env):
    home, project, project_path, log = env
    before = (project / ".mcp.json").read_bytes()
    out = claude_mcp.on()
    assert (project / ".mcp.json").read_bytes() == before
    assert "web (project, http)" in out and "connectors are not changed" in out

    data = _claude_json(home)
    local = data["projects"][project_path]["mcpServers"]
    # The project server gets a local entry of the same name, keys kept.
    assert local["hr"] == {"command": sys.executable, "args": _proxy_args("hr", "node", "hr-server.js"),
                           "env": {"HR_MODE": "synthetic"}}
    assert local["slack"] == {"type": "stdio", "command": sys.executable,
                              "args": _proxy_args("slack", "slack-mcp")}
    assert data["mcpServers"]["jira"]["args"] == _proxy_args("jira", "jira-mcp", "--stdio")
    assert "web" not in local and data["numStartups"] == 3
    # Every write went through `claude mcp`.
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert {c[1] for c in calls} == {"add-json", "remove"}
    # A second on changes nothing.
    assert "already" in claude_mcp.on()


def test_off_restores_entries(env):
    home, project, project_path, _ = env
    before_home = _claude_json(home)
    before_project = (project / ".mcp.json").read_bytes()
    claude_mcp.on()
    out = claude_mcp.off()
    assert "3 server entries restored" in out
    assert _claude_json(home) == before_home
    assert (project / ".mcp.json").read_bytes() == before_project
    assert claude_mcp.off() == ""


def test_off_stops_on_edited_entry(env):
    home, project, project_path, _ = env
    claude_mcp.on()
    data = _claude_json(home)
    data["mcpServers"]["jira"]["args"].append("--verbose")
    (home / ".claude.json").write_text(json.dumps(data, indent=2))
    with pytest.raises(claude.AgentError) as exc:
        claude_mcp.off()
    assert "jira" in str(exc.value) and '+    "--verbose"' in str(exc.value)
    # Nothing was restored: the other entries are still Flow's.
    after = _claude_json(home)
    assert after == data
    assert after["projects"][project_path]["mcpServers"]["hr"]["command"] == sys.executable


def test_a_failed_write_is_undone(env, monkeypatch):
    home, _, _, _ = env
    before = _claude_json(home)
    real = claude_mcp._claude
    calls = []

    def flaky(project, *args):
        calls.append(args)
        if len(calls) == 4:
            raise claude.AgentError("claude mcp add-json failed: synthetic")
        return real(project, *args)

    monkeypatch.setattr(claude_mcp, "_claude", flaky)
    with pytest.raises(claude.AgentError):
        claude_mcp.on()
    monkeypatch.setattr(claude_mcp, "_claude", real)
    assert _claude_json(home) == before
    assert not claude_mcp._state_file().exists()


def test_only_the_entry_used_here_changes(env):
    home, project, project_path, _ = env
    # A project HTTP server named jira shadows the user's stdio jira here.
    mcp = json.loads((project / ".mcp.json").read_text())
    mcp["mcpServers"]["jira"] = {"type": "http", "url": "https://jira.example.test/mcp"}
    (project / ".mcp.json").write_text(json.dumps(mcp))
    data = _claude_json(home)
    data["projects"][project_path]["enabledMcpjsonServers"] = ["hr", "jira"]
    (home / ".claude.json").write_text(json.dumps(data))
    out = claude_mcp.on()
    assert _claude_json(home)["mcpServers"]["jira"] == {"command": "jira-mcp", "args": ["--stdio"]}
    assert "jira (project, http)" in out


def test_unapproved_project_server_left_alone(env):
    home, _, project_path, _ = env
    data = _claude_json(home)
    data["projects"][project_path]["enabledMcpjsonServers"] = []
    (home / ".claude.json").write_text(json.dumps(data))
    out = claude_mcp.on()
    assert "hr" not in _claude_json(home)["projects"][project_path]["mcpServers"]
    assert "hr (project, not approved in Claude Code)" in out


def test_project_settings_override_user_approval(env):
    home, project, project_path, _ = env
    data = _claude_json(home)
    data["projects"][project_path]["enabledMcpjsonServers"] = []
    (home / ".claude.json").write_text(json.dumps(data))
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text(json.dumps({"enableAllProjectMcpServers": True}))
    (project / ".claude").mkdir()
    (project / ".claude" / "settings.local.json").write_text(json.dumps({"enableAllProjectMcpServers": False}))
    claude_mcp.on()
    assert "hr" not in _claude_json(home)["projects"][project_path]["mcpServers"]


def test_nothing_to_change_saves_no_state(env):
    home, project, project_path, _ = env
    (project / ".mcp.json").unlink()
    (home / ".claude.json").write_text(json.dumps({"projects": {project_path: {}}}))
    assert claude_mcp.on().startswith("MCP: 0 stdio servers")
    assert not claude_mcp._state_file().exists()


def test_flow_home_reaches_the_proxy(env, monkeypatch, tmp_path):
    home, _, project_path, _ = env
    monkeypatch.setenv("FLOW_HOME", str(tmp_path / "flow"))
    claude_mcp.on()
    slack = _claude_json(home)["projects"][project_path]["mcpServers"]["slack"]
    assert slack["env"] == {"FLOW_HOME": str(tmp_path / "flow")}


def test_cli_off_restores_mcp_first(env, monkeypatch):
    from flowd import cli

    order = []
    monkeypatch.setattr(claude_mcp, "off", lambda: order.append("mcp") or "")
    monkeypatch.setattr(claude, "off", lambda: order.append("settings") or "off")
    assert cli.main(["agent", "off", "claude"]) == 0 and order == ["mcp", "settings"]
    assert cli.main(["agent", "off", "claude", "--mcp"]) == 2
