"""The App verifies a locally produced receipt using PR and policy data only."""

import base64
import json
from pathlib import Path
import subprocess
import sys

import pytest

from flowd.check import github, receipt

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "skills/flow-prove/scripts/flowd.py"
pytestmark = pytest.mark.skipif(not SCRIPT.is_file(), reason="the gate needs its pinned Flow source checkout")
REPO = "org/project"
NUMBER = 17
HEAD = "a" * 40
BASE = "b" * 40
KEY = bytes(range(32))
CREDENTIAL = "app-installation-token"
POLICY = b'{"checks":[{"name":"test","argv":["echo","ok"]}]}'
API = "https://api.invalid"


class FakeGitHub:
    def __init__(self, runner):
        self.runner = runner
        self.head = HEAD
        self.policies = {HEAD: POLICY, BASE: POLICY}
        self.pull = {"number": NUMBER, "state": "open", "head": {"sha": HEAD},
                     "base": {"repo": {"full_name": REPO}, "sha": BASE, "ref": "main"}}
        checks = [{"name": "test", "argv_sha256": runner.digest(runner.canonical(["echo", "ok"])),
                   "exit_code": 0, "stdout_sha256": "f" * 64, "stderr_sha256": "f" * 64}]
        self.proof = {"schema": runner.SCHEMA, "head": HEAD, "checks": checks, "status": "passed",
                      "policy_sha256": runner.digest(POLICY), "run_id": "run-fixture"}
        self.set_proof(self.proof)
        self.default_branch = "main"
        self.second_pull_change = {}
        self.pulls = 0
        self.writes = []

    def set_proof(self, proof):
        data = self.runner.canonical({"proof": proof, "hmac_sha256": self.runner.seal(KEY, proof)}) + b"\n"
        self.pull["body"] = self.runner.receipt_marker(data)

    def request(self, method, url, token, body=None):
        assert token == CREDENTIAL
        path = url.removeprefix(f"{API}/repos/{REPO}")
        if method != "GET":
            self.writes.append((method, path, body))
            return {"id": 27}
        if path == "":
            return {"full_name": REPO, "default_branch": self.default_branch}
        if path == f"/pulls/{NUMBER}":
            self.pulls += 1
            if self.pulls == 2:
                self.pull.update(self.second_pull_change)
            return self.pull
        policy_path = "/contents/.flow/prove.json?ref="
        assert path.startswith(policy_path), path
        sha = path.removeprefix(policy_path)
        content = self.policies.get(sha)
        if content is None:
            raise github.GateError("Policy is missing")
        return {"type": "file", "encoding": "base64", "content": base64.b64encode(content).decode()}

    def verify(self, expected):
        assert receipt.check_receipt(REPO, NUMBER, self.head, "main", CREDENTIAL, api=API) is expected
        start, finish = self.writes
        assert start == ("POST", "/check-runs", {"name": "flow/prove", "head_sha": self.head, "status": "in_progress"})
        assert finish[:2] == ("PATCH", "/check-runs/27")
        assert finish[2]["status"] == "completed"
        assert finish[2]["conclusion"] == ("success" if expected else "failure")


@pytest.fixture
def gh(monkeypatch):
    fake = FakeGitHub(receipt._skill_runner())
    monkeypatch.setattr(github, "_request", fake.request)
    monkeypatch.setenv("FLOW_KEY", base64.b64encode(KEY).decode())
    return fake


def test_producer_to_live_pr_check(gh, tmp_path, monkeypatch):
    # Generate the exact bytes a developer would publish, with a real committed
    # policy and detached Git snapshot. The gate reads only the fake API.
    repo = tmp_path / "repo"
    repo.mkdir()
    policy = repo / ".flow" / "prove.json"
    policy.parent.mkdir()
    policy.write_bytes(POLICY)
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Test", "-c", "user.email=t@example.org",
                                                 "commit", "-qm", "fixture"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    monkeypatch.setenv("FLOW_HOME", str(tmp_path / "private"))
    run = subprocess.run([sys.executable, "-I", str(SCRIPT), "prove", "--repo", str(repo)],
                         capture_output=True, text=True, check=True)
    result = json.loads(run.stdout)
    gh.head = result["head"]
    gh.pull["head"]["sha"] = gh.head
    gh.pull["body"] = gh.runner.receipt_marker(Path(result["receipt"]).read_bytes())
    gh.policies[gh.head] = POLICY
    gh.verify(True)
    assert gh.pulls == 2


@pytest.mark.parametrize("body", [None, "<!-- flow-proof:v1 ??? -->",
                                  "<!-- flow-proof:v1 " + "A" * 32772 + " -->"])
def test_missing_or_malformed_block(gh, body):
    gh.pull["body"] = body
    gh.verify(False)


def test_refuse_duplicate_blocks(gh):
    gh.pull["body"] += "\n" + gh.pull["body"]
    gh.verify(False)


@pytest.mark.parametrize("encoded", ["", base64.b64encode(bytes(reversed(KEY))).decode()])
def test_protected_key_required(gh, monkeypatch, encoded):
    monkeypatch.setenv("FLOW_KEY", encoded)
    gh.verify(False)


@pytest.mark.parametrize("patch", [{"head": BASE}, {"checks": []}, {"policy_sha256": "0" * 64}])
def test_signed_receipt_must_match_head_and_policy(gh, patch):
    gh.set_proof({**gh.proof, **patch})
    gh.verify(False)


@pytest.mark.parametrize("patch,status", [({"argv_sha256": "f" * 64}, "passed"),
                                           ({"name": "other"}, "passed"), ({"exit_code": 2}, "failed")])
def test_signed_result_must_pass_exact_command(gh, patch, status):
    gh.proof["checks"][0].update(patch)
    gh.set_proof({**gh.proof, "status": status})
    gh.verify(False)


@pytest.mark.parametrize("sha,policy", [(BASE, None), (HEAD, None), (HEAD, POLICY + b"\n")])
def test_policy_at_head_and_protected_base(gh, sha, policy):
    gh.policies[sha] = policy
    gh.verify(False)


@pytest.mark.parametrize("patch", [{"head": {"sha": BASE}}, {"state": "closed"}, {"number": NUMBER + 1},
                                  {"base": {"ref": "other", "repo": {"full_name": REPO}}},
                                  {"base": {"ref": "main", "repo": {"full_name": "other/org"}}}])
def test_pull_identity_must_match_event(gh, patch):
    gh.pull.update(patch)
    gh.verify(False)


def test_base_must_be_current_default_branch(gh):
    gh.default_branch = "new-default"
    gh.verify(False)


@pytest.mark.parametrize("patch", [{"head": {"sha": "c" * 40}}, {"body": ""},
                                   {"base": {"ref": "other", "repo": {"full_name": REPO}}}])
def test_pull_update_during_verification(gh, patch):
    gh.second_pull_change = patch
    gh.verify(False)
