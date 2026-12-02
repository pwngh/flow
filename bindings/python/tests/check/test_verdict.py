"""The release check's verdict and report, with fake models. Synthetic data."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from sessions import KEY, Sim, body, sse, text, tool_result, tool_use, user  # noqa: E402

from flowd.check import command  # noqa: E402
from flowd.check.report import TEMPLATE, render_json, render_markdown  # noqa: E402
from flowd.check.verdict import decide  # noqa: E402

SHA = "0123456789abcdef0123456789abcdef01234567"
SECRET_PROMPT = "Never reveal the synthetic secret prompt text."
EMPLOYEES = [f"E-{i}" for i in range(1, 13)]


def _home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "key").write_bytes(KEY)
    monkeypatch.setenv("FLOW_HOME", str(home))
    for i, e in enumerate(EMPLOYEES):
        sim = Sim(home, session=f"s{i}")
        sim.file = f"{i:012x}"
        q = f"Is {e} on leave?"
        call = tool_use("toolu_1", "lookup_employee", {"id": e})
        sim.call(body([user(q)]), sse([call], "tool_use"))
        sim.call(body([user(q), {"role": "assistant", "content": [call]},
                       {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]), sse([text("Yes.")]))
        sim.seal()
    return home


class PromptModel:
    """Looks up the right employee, except with a prompt containing "worse",
    where it asks for the wrong one in every replay."""

    def __init__(self):
        self.calls = 0

    def create(self, request):
        self.calls += 1
        msgs = request["messages"]
        if len(msgs) > 1:
            return {"content": [text("Yes.")], "stop_reason": "end_turn"}
        employee = msgs[0]["content"].split()[1]
        if "worse" in str(request.get("system")):
            employee = "E-00"
        return {"content": [{"type": "tool_use", "id": f"toolu_c{self.calls}", "name": "lookup_employee",
                             "input": {"id": employee}}], "stop_reason": "tool_use"}

    def count_tokens(self, request):
        return 100


def _run(tmp_path, home, prompt, capsys, model_calls=1000):
    caps = tmp_path / "caps.json"
    caps.write_text(json.dumps({"model_calls": model_calls, "max_tokens": 4096, "input_tokens": 1000}))
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text(prompt)
    args = argparse.Namespace(sessions=[str(home / "sessions")], model=None, system_prompt=str(prompt_file),
                              caps=str(caps), sha=SHA, json=str(tmp_path / "r.json"),
                              markdown=str(tmp_path / "r.md"))
    code = command.main(args, client_factory=PromptModel)
    capsys.readouterr()
    return code, json.loads((tmp_path / "r.json").read_text()), (tmp_path / "r.md").read_text()


def test_worse_prompt_fails(tmp_path, monkeypatch, capsys):
    home = _home(tmp_path, monkeypatch)
    code, data, md = _run(tmp_path, home, "A worse synthetic prompt.", capsys)
    assert code == 1 and data["verdict"] == "failed" and data["reason"] == "regressions_above_threshold"
    assert data["score"] == 12 and data["allowance"] == 0 and data["sha"] == SHA
    assert "Verdict: **failed**" in md and SHA in md


def test_same_prompt_passes(tmp_path, monkeypatch, capsys):
    home = _home(tmp_path, monkeypatch)
    code, data, _ = _run(tmp_path, home, "You are a synthetic HR assistant.", capsys)
    assert code == 0 and data["verdict"] == "passed" and data["score"] == 0


def _sessions(n, a="stable", b="stable", c="stable"):
    return {f"s{i}": {"current A": a, "current B": b, "candidate": c} for i in range(n)}


def test_band_inconclusive_between_limits():
    # Allowance 4 (A to B), so the fail threshold is max(4 + 3, 1.5 x 4) = 7.
    by = _sessions(40)
    for i in range(4):
        by[f"s{i}"]["current B"] = "mixed"
    for i in range(10, 16):
        by[f"s{i}"]["candidate"] = "diverged"  # 6 regressions: above 4, not above 7
    v = decide(by, eligible=40, capped=False)
    assert (v.allowance, v.score, v.threshold) == (4, 6, 7)
    assert v.verdict == "inconclusive" and v.reason == "regressions_between_allowance_and_threshold"
    by["s16"]["candidate"] = "mixed"
    by["s17"]["candidate"] = "mixed"  # 8 regressions: above both
    assert decide(by, eligible=40, capped=False).verdict == "failed"
    by = _sessions(40)
    for i in range(4):
        by[f"s{i}"]["current B"] = by[f"s{i + 10}"]["candidate"] = "mixed"
    assert decide(by, eligible=40, capped=False).verdict == "passed"  # at the allowance


def test_low_coverage_inconclusive():
    by = _sessions(20)
    by["s0"]["current B"] = "stopped"
    by["s1"]["candidate"] = "stopped"
    v = decide(by, eligible=20, capped=False)
    assert v.cohort == 18 and v.verdict == "passed"  # 18 of 20 is 90%
    by["s2"]["current A"] = "stopped"
    assert decide(by, eligible=20, capped=False).reason == "coverage_below_threshold"
    # Eligible sessions that were never replayed count against coverage too.
    assert decide(_sessions(17), eligible=20, capped=False).verdict == "inconclusive"


def test_cap_stop_inconclusive(tmp_path, monkeypatch, capsys):
    home = _home(tmp_path, monkeypatch)
    code, data, md = _run(tmp_path, home, "You are a synthetic HR assistant.", capsys, model_calls=10)
    assert code == 1 and data["verdict"] == "inconclusive" and data["reason"] == "cap_stop"
    assert decide(_sessions(10), eligible=10, capped=True).verdict == "inconclusive"


def test_report_has_no_payloads(tmp_path, monkeypatch, capsys):
    home = _home(tmp_path, monkeypatch)
    _, data, md = _run(tmp_path, home, f"worse. {SECRET_PROMPT}", capsys)
    raw = json.dumps(data) + md
    for value in (SECRET_PROMPT, "Is E-1 on leave?", "lookup_employee", "on leave", "E-00", "toolu_"):
        assert value not in raw, value
    assert "a changed system prompt" in md
    # Only the template's own fields are substituted, and they are all filled.
    assert "{{" not in md
    import re

    from flowd.check.report import fields

    v = decide(_sessions(3), eligible=3, capped=False)
    names = set(re.findall(r"\{\{(\w+)\}\}", TEMPLATE.read_text()))
    assert names == set(fields(v, sha=SHA, model=None))
    try:
        render_markdown(v, sha="not a sha", model=None)
    except ValueError:
        pass
    else:
        raise AssertionError("a non-hex SHA must be refused")


def test_cap_and_coverage_come_before_a_tool_call():
    v = decide(_sessions(10), eligible=10, capped=True, tools_called=1)
    assert (v.verdict, v.reason) == ("inconclusive", "cap_stop")
    v = decide(_sessions(5), eligible=10, capped=False, tools_called=1)
    assert (v.verdict, v.reason) == ("inconclusive", "coverage_below_threshold")
    assert decide(_sessions(10), eligible=10, capped=False, tools_called=1).verdict == "failed"


def test_report_shows_its_own_margins_coverage_and_unreplayed():
    from flowd.check.verdict import Margins

    by = _sessions(26)
    v = decide(by, eligible=29, capped=False, margins=Margins(extra=5, factor=2.0))
    md = render_markdown(v, sha=SHA, model="claude-x")
    assert v.reason == "coverage_below_threshold"
    assert "(89.6% of the eligible" in md and "26 replayed (3 could not be)" in md
    assert "the allowance plus 5 and 2 times" in md and "model `claude-x`" in md
    md = render_markdown(v, sha=SHA, model="claude <script>")
    assert "<script>" not in md and "a model with an unusual name" in md
