#!/usr/bin/env python3
"""Milestone 3's run: synthetic sessions, replayed on two models.

    python scripts/replay_done_when.py --out DIR [--sessions 50] --models MODEL_A MODEL_B [--fake]

1. Records ``--sessions`` synthetic sessions: each is one question to a
   synthetic HR, Jira and Slack assistant (its tools run in this process on
   made-up data), answered by MODEL_A, and written as a sealed flow-session
   file under DIR through the real recorder, the way the gateway would feed it.
2. Replays them with ``flow replay``'s three sets twice: the candidate is
   MODEL_A itself (calibration: current A against current B, and a candidate
   that is the same model) and then MODEL_B.
3. Replays once more with a model-call cap too small to finish, which must
   come out inconclusive.

It prints the counts per set, the model calls and the input and output
tokens the model reported, and writes them to DIR/report.json. Tools
called during replay: 0, by construction.

With ``--fake`` everything runs offline against a scripted model (for CI and
to check the script). Without it, it calls the Anthropic API with
ANTHROPIC_API_KEY and spends money: that run is the owner's.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "bindings" / "python" / "tests" / "fixtures"

SYSTEM = ("You are a synthetic HR assistant for a test company. Use the tools to look things up "
          "before you answer. Every record is made up.")
EMPLOYEES = ["E-17", "E-23", "E-02", "E-99"]
QUESTIONS = [
    "Is employee {e} on leave?",
    "Who is the manager of employee {e}?",
    "Find open Jira tickets about the onboarding checklist, then tell me how many there are.",
    "Is employee {e} active? If they are, post 'welcome back' to #hr-team on Slack.",
    "Look up employee {e} and create a Jira ticket to update their record.",
]


# Made-up records, the same as the synthetic MCP server's.
DATA = {
    "E-17": {"name": "Avery Example", "status": "on leave until 2026-05-04", "manager": "E-02"},
    "E-23": {"name": "Jordan Sample", "status": "active", "manager": "E-02"},
    "E-02": {"name": "Riley Placeholder", "status": "active", "manager": None},
}
TICKETS = [
    {"key": "HR-101", "summary": "Onboarding checklist for E-23", "status": "Open"},
    {"key": "HR-102", "summary": "Update the onboarding checklist template", "status": "Open"},
    {"key": "HR-090", "summary": "Leave paperwork for E-17", "status": "Done"},
]


def tools_and_runner():
    created, posted = [], []

    def run(name, args):
        if name == "hr_lookup_employee":
            return json.dumps(DATA.get(args.get("id"), {"error": f"no employee {args.get('id')}"}))
        if name == "jira_search":
            text, status = str(args.get("text", "")).lower(), args.get("status", "Open")
            return json.dumps([t for t in TICKETS + created if text in t["summary"].lower() and t["status"] == status])
        if name == "jira_create_ticket":
            created.append({"key": f"HR-{200 + len(created)}", "summary": args.get("summary"), "status": "Open"})
            return json.dumps(created[-1])
        if name == "slack_post_message":
            posted.append(args)
            return json.dumps({"ok": True})
        return json.dumps({"error": f"no tool {name}"})

    obj = {"type": "object"}
    tools = [
        {"name": "hr_lookup_employee", "description": "Look up an employee record by id, such as E-17.",
         "input_schema": {**obj, "properties": {"id": {"type": "string"}}, "required": ["id"]}},
        {"name": "jira_search", "description": "Search Jira tickets whose summary contains the text.",
         "input_schema": {**obj, "properties": {"text": {"type": "string"}, "status": {"type": "string"}},
                          "required": ["text"]}},
        {"name": "jira_create_ticket", "description": "Create a Jira ticket in the HR project.",
         "input_schema": {**obj, "properties": {"summary": {"type": "string"}}, "required": ["summary"]}},
        {"name": "slack_post_message", "description": "Post a message to a Slack channel.",
         "input_schema": {**obj, "properties": {"channel": {"type": "string"}, "text": {"type": "string"}},
                          "required": ["channel", "text"]}},
    ]
    return tools, run


class FakeAssistant:
    """Offline stand-in for a model: looks up the employee named in the
    question once, then answers. ``drift`` makes a share of first turns ask
    for a different employee (a different model's behaviour)."""

    def __init__(self, drift: float = 0.0, seed: int = 0):
        import random

        self.drift, self.random, self.n = drift, random.Random(seed), 0

    def create(self, request):
        self.n += 1
        msgs = request["messages"]
        usage = {"input_tokens": 200 * len(msgs), "output_tokens": 30}
        if len(msgs) == 1:
            words = [w.strip("?.,") for w in str(msgs[0]["content"]).split()]
            employee = next((w for w in words if w.startswith("E-")), "E-17")
            if self.random.random() < self.drift:
                employee = "E-02" if employee != "E-02" else "E-23"
            use = {"type": "tool_use", "id": f"toolu_f{self.n}", "name": "hr_lookup_employee",
                   "input": {"id": employee}}
            return {"type": "message", "role": "assistant", "content": [use], "stop_reason": "tool_use",
                    "usage": usage}
        return {"type": "message", "role": "assistant", "content": [{"type": "text", "text": "Done."}],
                "stop_reason": "end_turn", "usage": usage}

    def count_tokens(self, request):
        return 200 * len(request["messages"])


class Metered:
    """Counts calls and the usage the model reports."""

    def __init__(self, client):
        self.client, self.calls, self.input_tokens, self.output_tokens = client, 0, 0, 0

    def create(self, request):
        self.calls += 1
        answer = self.client.create(request)
        usage = answer.get("usage") or {}
        self.input_tokens += int(usage.get("input_tokens") or 0)
        self.output_tokens += int(usage.get("output_tokens") or 0)
        return answer

    def count_tokens(self, request):
        return self.client.count_tokens(request)


def record_corpus(out: Path, client, model: str, n: int) -> list[Path]:
    """Record n synthetic sessions answered by ``model``, as sealed files."""
    sys.path.insert(0, str(FIXTURES))
    from sessions import KEY, Sim

    tools, run = tools_and_runner()
    for i in range(n):
        question = QUESTIONS[i % len(QUESTIONS)].format(e=EMPLOYEES[i % len(EMPLOYEES)])
        sim = Sim(out / "home", session=f"done-when-{i:03d}")
        sim.file = f"{i:012x}"
        request = {"model": model, "max_tokens": 1024, "system": SYSTEM, "tools": tools,
                   "messages": [{"role": "user", "content": question}]}
        for _ in range(8):  # at most 8 rounds; a session still asking for tools then is left incomplete
            answer = client.create(copy.deepcopy(request))
            stream = _as_sse(answer)
            sim.call(copy.deepcopy(request), stream)
            uses = [b for b in answer.get("content") or [] if b.get("type") == "tool_use"]
            if not uses:
                break
            request["messages"].append({"role": "assistant", "content": answer["content"]})
            request["messages"].append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": u["id"], "content": run(u["name"], u["input"])} for u in uses]})
        sim.seal()
    (out / "home" / "key").write_bytes(KEY)
    return sorted((out / "home" / "sessions").rglob("*.jsonl"))


def _as_sse(answer: dict) -> bytes:
    """The answer as the stream the gateway would have copied."""
    sys.path.insert(0, str(FIXTURES))
    from sessions import sse

    blocks = [{k: v for k, v in b.items() if k in ("type", "id", "name", "input", "text")}
              for b in answer.get("content") or [] if b.get("type") in ("text", "tool_use")]
    return sse(blocks, answer.get("stop_reason") or "end_turn", model=answer.get("model") or "claude",
               usage={k: v for k, v in (answer.get("usage") or {}).items() if isinstance(v, int)})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True, help="a new folder for the corpus and the report")
    parser.add_argument("--sessions", type=int, default=50)
    parser.add_argument("--models", nargs=2, required=True, metavar=("MODEL_A", "MODEL_B"))
    parser.add_argument("--fake", action="store_true", help="offline, with a scripted model")
    args = parser.parse_args()
    if args.models[0] == args.models[1]:
        parser.error("give two different models")

    from flowd.replay.caps import Budget, Caps
    from flowd.replay.command import load_chains
    from flowd.replay.sets import SETS, run_sets
    from flowd.session.home import read_key

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    if args.fake:
        make = {args.models[0]: lambda: FakeAssistant(0.0, 1), args.models[1]: lambda: FakeAssistant(0.2, 2)}
    else:
        from flowd.replay.model import AnthropicModel
        make = {m: AnthropicModel for m in args.models}

    capture = Metered(make[args.models[0]]())
    record_corpus(out, capture, args.models[0], args.sessions)
    home = out / "home"
    chains, left_out = load_chains([str(home / "sessions")], read_key(home))
    if len(chains) != args.sessions:
        # Stop before the paid replays: the corpus must be whole.
        print(f"only {len(chains)} of {args.sessions} recorded sessions are eligible; not replaying:",
              file=sys.stderr)
        for cid, why in left_out.items():
            print(f"  {cid}: {why}", file=sys.stderr)
        return 1
    caps = Caps(model_calls=100_000, max_tokens=4096, input_tokens=100_000)

    class ByModel:
        """Send each request to the client for its model (the fake models differ)."""

        def __init__(self):
            self.clients = {m: Metered(make[m]()) for m in args.models}

        def create(self, request):
            return self.clients[request["model"]].create(request)

        def count_tokens(self, request):
            return self.clients[request["model"]].count_tokens(request)

    report = {"sessions_recorded": args.sessions, "chains_eligible": len(chains), "left_out": left_out,
              "capture": vars(capture) | {"client": None}, "runs": {}}
    for label, candidate in (("calibration", args.models[0]), ("candidate", args.models[1])):
        client = ByModel()
        result = run_sets(chains, client, model=candidate, budget=Budget(caps, client))
        report["runs"][label] = {
            "candidate": candidate, "sets": {s: dict(result.counts(s)) for s in SETS},
            "inconclusive": result.capped, "model_calls": result.model_calls,
            "tools_called": result.tools_called, "unreplayable": result.unreplayable,
            "usage": {m: {"calls": c.calls, "input_tokens": c.input_tokens, "output_tokens": c.output_tokens}
                      for m, c in client.clients.items()},
        }
    client = ByModel()
    tiny = Caps(model_calls=5, max_tokens=4096, input_tokens=100_000)
    capped = run_sets(chains, client, model=args.models[1], budget=Budget(tiny, client))
    report["runs"]["cap stop"] = {
        "inconclusive": capped.capped, "model_calls": capped.model_calls,
        "usage": {m: {"calls": c.calls, "input_tokens": c.input_tokens, "output_tokens": c.output_tokens}
                  for m, c in client.clients.items()},
    }
    report["capture"].pop("client", None)

    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"Recorded {args.sessions} synthetic sessions; {len(chains)} eligible chains.")
    for label in ("calibration", "candidate"):
        r = report["runs"][label]
        print(f"\n{label} (candidate {r['candidate']}): model calls {r['model_calls']}, tools called {r['tools_called']}"
              f"{', INCONCLUSIVE' if r['inconclusive'] else ''}")
        for status in ("stable", "mixed", "diverged", "stopped"):
            print(f"  {status:<9}" + "".join(f"{r['sets'][s].get(status, 0):>12}" for s in SETS))
    print(f"\ncap stop run: inconclusive = {report['runs']['cap stop']['inconclusive']}")
    print(f"Report: {out / 'report.json'}")
    failed = [label for label in ("calibration", "candidate")
              if report["runs"][label]["unreplayable"] or report["runs"][label]["inconclusive"]
              or sum(report["runs"][label]["sets"]["current A"].values()) != len(chains)
              or any(counts.get("stopped") for counts in report["runs"][label]["sets"].values())]
    if failed or not report["runs"]["cap stop"]["inconclusive"]:
        print(f"NOT DONE: {', '.join(failed) or 'the cap-stop run was not inconclusive'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
