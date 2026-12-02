"""Three independent sets of three replays, per-session outcomes, and the
``flow replay`` command. Fake models only; synthetic data."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from sessions import KEY, Sim, body, sse, text, tool_result, tool_use, user  # noqa: E402

from flowd.replay import command  # noqa: E402
from flowd.replay.caps import Budget, Caps  # noqa: E402
from flowd.replay.sets import SETS, classify, run_sets  # noqa: E402
from flowd.replay.loop import Outcome  # noqa: E402


def _record(home, sid, employee):
    sim = Sim(home, session=sid)
    sim.file = sid.rjust(12, "0")[-12:]
    q = f"Is {employee} on leave?"
    call = tool_use("toolu_1", "lookup_employee", {"id": employee})
    sim.call(body([user(q)]), sse([call], "tool_use"))
    sim.call(body([user(q), {"role": "assistant", "content": [call]},
                   {"role": "user", "content": [tool_result("toolu_1", "on leave")]}]), sse([text("Yes.")]))
    sim.seal()
    return sim


class PolicyModel:
    """Asks for the recorded lookup, except where ``wrong`` says to ask for
    another employee: (model, employee) -> how many of the replays go wrong."""

    def __init__(self, wrong=None):
        self.wrong = dict(wrong or {})
        self.calls = 0

    def create(self, request):
        self.calls += 1
        msgs = request["messages"]
        if len(msgs) > 1:
            return {"content": [text("Yes.")], "stop_reason": "end_turn"}
        employee = msgs[0]["content"].split()[1]
        key = (request["model"], employee)
        if self.wrong.get(key, 0) > 0:
            self.wrong[key] -= 1
            employee = "E-00"
        return {"content": [{"type": "tool_use", "id": f"toolu_c{self.calls}", "name": "lookup_employee",
                             "input": {"id": employee}}], "stop_reason": "tool_use"}

    def count_tokens(self, request):
        return 100


def test_classify():
    m, d, s = Outcome("matched"), Outcome("diverged"), Outcome("stopped")
    assert [classify(x) for x in ([m, m, m], [m, d, m], [d, d, d], [m, m, s])] == \
        ["stable", "mixed", "diverged", "stopped"]


def test_three_sets_outcomes(tmp_path):
    chains = {}
    for i, employee in enumerate(("E-1", "E-2", "E-3")):
        sim = _record(tmp_path / f"h{i}", f"s{i}", employee)
        (c,) = sim.derive().chains
        chains[employee] = c
    # The candidate gets E-2 wrong every time and E-3 once.
    model = PolicyModel({("claude-cand", "E-2"): 3, ("claude-cand", "E-3"): 1})
    budget = Budget(Caps(model_calls=100, max_tokens=4096, input_tokens=1000), model)
    report = run_sets(chains, model, model="claude-cand", budget=budget)
    by = {s.id: s.by_set for s in report.sessions}
    assert by["E-1"] == {"current A": "stable", "current B": "stable", "candidate": "stable"}
    assert by["E-2"]["candidate"] == "diverged" and by["E-3"]["candidate"] == "mixed"
    assert report.counts("candidate") == {"stable": 1, "diverged": 1, "mixed": 1}
    assert report.counts("current A") == {"stable": 3}
    # 3 sets x 3 sessions x 3 replays; each stable replay is two calls, a wrong one one.
    assert report.model_calls == budget.calls == 2 * 27 - 4
    assert not report.capped and report.tools_called == 0
    # A cap hit anywhere marks the check inconclusive.
    small = Budget(Caps(model_calls=10, max_tokens=4096, input_tokens=1000), PolicyModel())
    report = run_sets(chains, PolicyModel(), model="claude-cand", budget=small)
    assert report.capped and "stopped" in report.counts("current A")


def test_flow_replay_command(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "key").write_bytes(KEY)
    monkeypatch.setenv("FLOW_HOME", str(home))
    _record(home, "s1", "E-1")
    caps = tmp_path / "caps.json"
    caps.write_text(json.dumps({"model_calls": 100, "max_tokens": 4096, "input_tokens": 1000}))
    args = argparse.Namespace(sessions=[str(home / "sessions")], model="claude-cand", system_prompt=None,
                              caps=str(caps), json=True)
    assert command.main(args, client_factory=PolicyModel) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["sets"] == {name: {"stable": 1} for name in SETS}
    assert out["tools_called"] == 0 and out["inconclusive"] is False
    args.json = False
    assert command.main(args, client_factory=PolicyModel) == 0
    assert "Tools called during replay: 0" in capsys.readouterr().out


def test_unreadable_system_prompt_file(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "key").write_bytes(KEY)
    monkeypatch.setenv("FLOW_HOME", str(home))
    caps = tmp_path / "caps.json"
    caps.write_text(json.dumps({"model_calls": 100, "max_tokens": 4096, "input_tokens": 1000}))
    bad = tmp_path / "prompt.txt"
    bad.write_bytes(b"\xff\xfe")
    for path in (bad, tmp_path / "missing.txt", ""):
        args = argparse.Namespace(sessions=[str(home)], model=None, system_prompt=str(path),
                                  caps=str(caps), json=False)
        assert command.main(args, client_factory=PolicyModel) == 2
        assert "system prompt" in capsys.readouterr().err
