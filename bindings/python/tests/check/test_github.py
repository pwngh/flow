"""The release gate's GitHub side, against a fake GitHub API: the candidate is
read at the head commit as data, and the check is posted by the app on that
commit. Nothing here reaches github.com."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from flowd.check.github import CHECK_NAME, GateError, post_check, read_candidate

ROOT = Path(__file__).resolve().parents[4]
HEAD = "a" * 40
BASE = "b" * 40
TOKEN = "app-installation-token-synthetic"


class FakeGitHub:
    """Contents by (path, ref), and every request kept."""

    def __init__(self, files):
        self.files = files
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                url = urlsplit(self.path)
                fake.requests.append(("GET", self.path, dict(self.headers), None))
                prefix = "/repos/owner/agent/contents/"
                ref = dict(p.split("=", 1) for p in url.query.split("&") if "=" in p).get("ref")
                content = fake.files.get((unquote(url.path[len(prefix):]), ref)) if url.path.startswith(prefix) else None
                if content is None:
                    return self._reply(404, {"message": "Not Found"})
                if isinstance(content, dict):  # a directory listing or another non-file answer
                    return self._reply(200, content)
                self._reply(200, {"type": "file", "encoding": "base64",
                                  "content": base64.b64encode(content).decode()})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(("POST", self.path, dict(self.headers), body))
                self._reply(201, {"id": 1})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def test_candidate_read_as_data(tmp_path):
    marker = tmp_path / "ran"
    files = {
        ("flow/candidate.toml", HEAD): b'system_prompt = "prompts/candidate.txt"\n',
        ("prompts/candidate.txt", HEAD): b"You are a synthetic HR assistant. Be brief.\n",
        # A script beside the candidate, which nothing may run.
        ("flow/run_me.py", HEAD): f"open({str(marker)!r}, 'w').write('ran')\n".encode(),
        ("flow/candidate.toml", BASE): b'model = "claude-base"\n',
    }
    out = tmp_path / "out"
    with FakeGitHub(files) as gh:
        found = read_candidate("owner/agent", HEAD, TOKEN, out, api=gh.url)
    assert found == {"system_prompt": str(out / "candidate-system-prompt.txt")}
    assert (out / "candidate-system-prompt.txt").read_bytes() == files[("prompts/candidate.txt", HEAD)]
    assert [p.name for p in out.iterdir()] == ["candidate-system-prompt.txt"]
    assert not marker.exists()
    # Only the two files, only at the head commit, only through the contents API.
    assert [(m, p) for m, p, _, _ in gh.requests] == [
        ("GET", f"/repos/owner/agent/contents/flow/candidate.toml?ref={HEAD}"),
        ("GET", f"/repos/owner/agent/contents/prompts/candidate.txt?ref={HEAD}"),
    ]
    assert all(h["Authorization"] == f"Bearer {TOKEN}" for _, _, h, _ in gh.requests)


@pytest.mark.parametrize("config, message", [
    (b'system_prompt = "../secrets.txt"\n', "relative path"),
    (b'system_prompt = "/etc/passwd"\n', "relative path"),
    (b'model = "claude-x"\nsystem_prompt = "p.txt"\n', "exactly one"),
    (b'model = "claude <x>"\n', "plain model id"),
    (b'model = "claude-x"\nrun = "make"\n', "exactly one"),
    (b"not toml = = =\n", "not valid TOML"),
])
def test_bad_candidates_refused(tmp_path, config, message):
    with FakeGitHub({("flow/candidate.toml", HEAD): config}) as gh, pytest.raises(GateError, match=message):
        read_candidate("owner/agent", HEAD, TOKEN, tmp_path, api=gh.url)
    with pytest.raises(GateError, match="40-character"):
        read_candidate("owner/agent", "main", TOKEN, tmp_path, api=gh.url)


def test_check_posted_by_app_on_head_sha(tmp_path):
    with FakeGitHub({}) as gh:
        post_check("owner/agent", HEAD, TOKEN, {"verdict": "passed", "reason": "within_allowance"}, "# report",
                   api=gh.url)
        post_check("owner/agent", HEAD, TOKEN, {"verdict": "inconclusive", "reason": "cap_stop"}, "# report",
                   api=gh.url)
        post_check("owner/agent", HEAD, TOKEN, {"verdict": "failed", "reason": "regressions_above_threshold"},
                   api=gh.url)
        post_check("owner/agent", HEAD, TOKEN, None, reason="the candidate file is missing", api=gh.url)
    posts = [(p, h, b) for m, p, h, b in gh.requests if m == "POST"]
    assert len(posts) == 4
    for path, headers, body in posts:
        assert path == "/repos/owner/agent/check-runs"
        assert headers["Authorization"] == f"Bearer {TOKEN}"  # the app's installation token
        assert body["name"] == CHECK_NAME == "flow/release-gate"
        assert body["head_sha"] == HEAD and body["status"] == "completed"
    assert [b["conclusion"] for _, _, b in posts] == ["success", "failure", "failure", "failure"]


def test_workflow_never_runs_the_pull_request():
    folder = ROOT / "actions" / "release-gate"
    if not folder.is_dir():
        pytest.skip("needs the checkout's actions folder (the wheel test runs without it)")
    workflow = (folder / "workflow.yml").read_text()
    action = (folder / "action.yml").read_text()
    assert "pull_request_target:" in workflow and "\n  pull_request:" not in workflow
    assert "github.event.pull_request.base.ref == github.event.repository.default_branch" in workflow
    assert "github.event.action != 'edited' || github.event.changes.base != null" in workflow
    # No step runs Python that the target repository could shadow.
    import re as _re

    assert not _re.search(r"python (?!-I)", action), "every python call is isolated (-I)"
    assert "permissions: {}" in workflow and "environment: flow-release-gate" in workflow
    assert workflow.index("concurrency:") > workflow.index("  gate:")  # in the job
    # The only checkout is the default branch's, without credentials.
    assert workflow.count("actions/checkout@") == 1
    assert "ref: ${{ github.event.repository.default_branch }}" in workflow
    assert "persist-credentials: false" in workflow
    assert "head.ref" not in workflow and "head.repo" not in workflow
    assert "actions/checkout" not in action
    # The head commit is only ever passed to the contents API reader and the check.
    assert workflow.count("github.event.pull_request.head.sha") == 1
    for line in action.splitlines():
        if "inputs.head-sha" in line:
            assert line.strip() == "HEAD_SHA: ${{ inputs.head-sha }}"
    # Every action is pinned to a full commit.
    import re

    for ref in re.findall(r"uses: ([^\s#]+)", workflow + action):
        assert re.search(r"@[0-9a-f]{40}$", ref) or ref.endswith("@FLOW_COMMIT_SHA"), ref


def test_error_messages_never_echo_repository_paths(tmp_path):
    evil = 'p.txt\n::set-output name=x::y'
    config = f'system_prompt = "{evil.encode("unicode_escape").decode()}"\n'.encode()
    files = {("flow/candidate.toml", HEAD): config, (evil, HEAD): {"type": "dir", "path": evil}}
    with FakeGitHub(files) as gh, pytest.raises(GateError) as err:
        read_candidate("owner/agent", HEAD, TOKEN, tmp_path, api=gh.url)
    assert "::" not in str(err.value) and "\n" not in str(err.value)


def test_receipt_workflow_reads_pull_request_as_data_only():
    folder = ROOT / "actions/release-gate"
    if not folder.is_dir():
        pytest.skip("needs the checkout's actions folder")
    workflow = (folder / "receipt-workflow.yml").read_text()
    assert "pull_request_target:" in workflow and "edited]" in workflow
    assert "github.event.pull_request.base.ref == github.event.repository.default_branch" in workflow
    assert "permissions: {}" in workflow and "environment: flow-proof" in workflow
    assert "cancel-in-progress: false" in workflow
    assert "github.event.pull_request.body" not in workflow
    assert "head.repo" not in workflow and "head.ref" not in workflow
    assert "actions/checkout" not in workflow and "run:" not in workflow
    assert workflow.count("uses: ") == 1
    assert "uses: pwngh/flow/actions/release-gate@FLOW_COMMIT_SHA" in workflow
    assert "mode: receipt" in workflow
    assert "flow-key: ${{ secrets.FLOW_PROOF_KEY }}" in workflow
    assert "anthropic-api-key" not in workflow
    assert "pull-request: ${{ github.event.pull_request.number }}" in workflow
    assert "head-sha: ${{ github.event.pull_request.head.sha }}" in workflow


def test_action_separates_replay_and_receipt_modes():
    metadata = ROOT / "actions/release-gate/action.yml"
    if not metadata.is_file():
        pytest.skip("needs the checkout's actions folder")
    action = metadata.read_text()
    assert "default: replay" in action
    steps = {step.splitlines()[0]: step for step in action.split("    - name: ")[1:]}
    receipt = steps["Verify the receipt on the live pull request"]
    assert "if: inputs.mode == 'receipt'" in receipt
    assert "python -I -S" in receipt and "flowd.check.receipt import main" in receipt
    assert "GH_APP_TOKEN: ${{ steps.app.outputs.token }}" in receipt
    assert "FLOW_KEY: ${{ inputs.flow-key }}" in receipt
    assert "BASE_REF: ${{ github.event.repository.default_branch }}" in receipt
    assert "--repo \"$REPO\" --pr \"$PR_NUMBER\" --head \"$HEAD_SHA\" --base-ref \"$BASE_REF\"" in receipt
    assert "${{" not in receipt.split("run: |", 1)[1]
    for name in ("Install the model SDK", "Read the candidate at the head commit, as data",
                 "Replay and decide", "Post flow/release-gate on the head commit"):
        assert "inputs.mode == 'replay'" in steps[name]
