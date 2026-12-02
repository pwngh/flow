"""The milestone 1 scripts: the capture check and the synthetic assistant."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).parent / "fixtures"))


def test_check_capture_reports_and_finds(tmp_path):
    script = ROOT / "scripts" / "check_capture.py"
    if not script.exists():
        pytest.skip("needs the checkout's scripts folder (the wheel test runs without it)")
    from sessions import KEY, Sim, body, sse, text, tool_result, tool_use, user

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    sim = Sim(home)
    (home / "key").write_bytes(KEY)
    call = tool_use("toolu_1", "hr_lookup_employee", {"id": "E-17"})
    prompt = [{"type": "text", "text": "<system-reminder>" + "synthetic reminder " * 40 + "</system-reminder>"},
              {"type": "text", "text": "M1RUNMARKER: Is E-17 on leave?"}]
    sim.call(body([{"role": "user", "content": prompt}]), sse([call], "tool_use"))
    sim.call(body([{"role": "user", "content": prompt}, {"role": "assistant", "content": [call]},
                   {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]), sse([text("Yes.")]))
    sim.seal()
    run = lambda *extra: subprocess.run(  # noqa: E731
        [sys.executable, str(script), "--home", str(home), *extra],
        capture_output=True, text=True, timeout=60)
    out = run("--show", "--find", "never-planted-value")
    assert out.returncode == 0, out.stderr
    assert "user message: M1RUNMARKER: Is E-17 on leave?" in out.stdout
    assert "tool call hr_lookup_employee id toolu_1: result linked" in out.stdout
    assert "sealed" in out.stdout and "eligible 1 (100%)" in out.stdout
    assert "1 of 1 tool calls linked" in out.stdout and "never-planted-value" not in out.stdout
    out = run("--find", "on leave")
    assert out.returncode == 1 and "FOUND" in out.stdout


def test_synthetic_assistant_lists_its_tools():
    pytest.importorskip("mcp")
    import asyncio

    from synthetic_assistant import build

    server = build()
    tools = asyncio.run(server.list_tools())
    assert {t.name for t in tools} == {"hr_lookup_employee", "jira_search", "jira_create_ticket",
                                       "slack_post_message"}
    # A ticket it creates is found by a search after.
    asyncio.run(server.call_tool("jira_create_ticket", {"summary": "Synthetic onboarding follow-up"}))
    found = asyncio.run(server.call_tool("jira_search", {"text": "follow-up"}))
    assert "HR-200" in str(found)
