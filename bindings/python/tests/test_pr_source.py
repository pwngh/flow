"""Exercise the standalone verifier's GitHub transport without external requests."""

import base64
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import runpy
import sys

import pytest


RUNNER = Path(__file__).resolve().parents[3] / "skills/flow-prove/scripts/flowd.py"
if not RUNNER.is_file():
    pytest.skip("requires the standalone runner in the checkout", allow_module_level=True)
read_source = runpy.run_path(str(RUNNER))["read_github_source"]

URL = "https://github.com/owner/base/pull/42"
HEAD = "a" * 40
BASE = "b" * 40
ROOT_TREE = "c" * 40
FLOW_TREE = "f" * 40
POLICY = b'{"checks":[{"name":"unit","argv":["make","test"]}]}\n'


def metadata(*, head=HEAD, body="PR text", base=BASE):
    return json.dumps({
        "number": 42, "body": body,
        "head": {"sha": head, "ref": "work", "repo": {"full_name": "fork/source"}},
        "base": {"sha": base, "ref": "main", "repo": {"full_name": "Owner/Base"}},
    }).encode()


def blob_id(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def tree(sha, entries, *, truncated=False):
    return json.dumps({"sha": sha, "truncated": truncated, "tree": entries}).encode()


def policy_replies(data=POLICY, *, mode="100644"):
    directory = {"path": ".flow", "type": "tree", "mode": "040000", "sha": FLOW_TREE}
    policy = {"path": "prove.json", "type": "blob", "mode": mode, "sha": blob_id(data)}
    commit = json.dumps({"sha": HEAD, "tree": {"sha": ROOT_TREE}}).encode()
    return [(200, commit), (200, tree(ROOT_TREE, [directory])),
            (200, tree(FLOW_TREE, [policy])), (200, data)]


@pytest.fixture
def github(monkeypatch):
    requests, replies = [], []

    class Connection:
        def __init__(self, host, *, timeout):
            assert host == "api.github.com"
            assert 0 < timeout <= 30

        def request(self, method, path, headers):
            assert method == "GET"
            requests.append((path, headers))

        def getresponse(self):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            status, data = reply
            response = io.BytesIO(data)
            response.status = status
            return response

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return requests, replies


@pytest.mark.parametrize("tokens,expected", [
    ({}, None),
    ({"GITHUB_TOKEN": "example-second"}, "example-second"),
    ({"GH_TOKEN": "example-first", "GITHUB_TOKEN": "example-second"}, "example-first"),
])
def test_fork_policy_at_frozen_head_and_credentials(github, monkeypatch, tokens, expected):
    requests, replies = github
    for name, value in tokens.items():
        monkeypatch.setenv(name, value)
    replies.extend([(200, metadata()), *policy_replies(), (200, metadata())])
    head, read_policy, body, reread = read_source(URL + "/?view=1#discussion", use_pr_body=True)
    assert (head, read_policy(), body) == (HEAD, POLICY, "PR text")
    reread()
    assert [path for path, _ in requests] == [
        "/repos/owner/base/pulls/42", f"/repos/owner/base/git/commits/{HEAD}",
        f"/repos/owner/base/git/trees/{ROOT_TREE}", f"/repos/owner/base/git/trees/{FLOW_TREE}",
        f"/repos/owner/base/git/blobs/{blob_id(POLICY)}",
        "/repos/owner/base/pulls/42",
    ]
    assert requests[-2][1]["Accept"] == "application/vnd.github.raw+json"
    assert all(h.get("Authorization") == (f"Bearer {expected}" if expected else None)
               for _, h in requests)


def test_symlink_policy_reads_its_own_blob(github):
    requests, replies = github
    target = b"../policy.json"
    replies.extend([(200, metadata()), *policy_replies(target, mode="120000")])
    _, read_policy, _, _ = read_source(URL, use_pr_body=True)
    assert read_policy() == target
    assert requests[-1][0] == f"/repos/owner/base/git/blobs/{blob_id(target)}"


@pytest.mark.parametrize("index,response", [
    (1, tree(ROOT_TREE, [])),
    (2, tree(FLOW_TREE, [])),
    (1, tree(ROOT_TREE, [{"path": ".flow", "type": "tree", "mode": "040000", "sha": FLOW_TREE}],
             truncated=True)),
    (1, tree(ROOT_TREE, [{"path": ".flow", "type": "blob", "mode": "120000", "sha": FLOW_TREE}])),
    (2, tree(FLOW_TREE, [{"path": "prove.json", "type": "tree", "mode": "040000", "sha": ROOT_TREE}])),
    (2, tree(FLOW_TREE, [{"path": "prove.json", "type": "blob", "mode": "100644", "sha": "../other"}])),
])
def test_unusable_tree_stops_before_fetching_blob(github, index, response):
    requests, replies = github
    replies.extend([(200, metadata()), *policy_replies()[:index], (200, response)])
    _, read_policy, _, _ = read_source(URL, use_pr_body=True)
    with pytest.raises(ValueError, match=r"(?i)tree|policy|\.flow|prove\.json"):
        read_policy()
    assert all("/git/blobs/" not in path for path, _ in requests)


@pytest.mark.parametrize("address", [
    "https://github.com/owner/base", "https://github.com/owner/base/pull/0",
    "http://github.com/owner/base/pull/42", "https://example.org/owner/base/pull/42",
    "https://user@github.com/owner/base/pull/42", "https://github.com/owner/../pull/42",
])
def test_bad_pr_urls_refused_before_io(github, address):
    requests, _ = github
    with pytest.raises(ValueError, match="GitHub PR URL"):
        read_source(address, use_pr_body=True)
    assert not requests


@pytest.mark.parametrize("status", [301, 403, 404, 429])
def test_no_redirect_or_failure_body_in_messages(github, monkeypatch, status):
    requests, replies = github
    monkeypatch.setenv("GH_TOKEN", "private-test-token")
    replies.append((status, b"private response"))
    with pytest.raises(ValueError, match=f"HTTP {status}") as error:
        read_source(URL, use_pr_body=True)
    assert len(requests) == 1
    assert "private" not in str(error.value).replace("private repositories", "")


def test_network_and_oversize_failures(github):
    _, replies = github
    replies.append(TimeoutError("private diagnostics"))
    with pytest.raises(ValueError, match="network access") as error:
        read_source(URL, use_pr_body=True)
    assert "private" not in str(error.value)
    replies.extend([(200, metadata()), *policy_replies(b"x" * (256 * 1024 + 1))])
    _, read_policy, _, _ = read_source(URL, use_pr_body=True)
    with pytest.raises(ValueError, match="size limit"):
        read_policy()


@pytest.mark.parametrize("changed,use_body,reject", [
    ({"head": "d" * 40}, True, True), ({"base": "e" * 40}, False, True),
    ({"body": "edited"}, True, True), ({"body": "edited"}, False, False),
])
def test_rechecks_live_pr_before_returning_verdict(github, changed, use_body, reject):
    _, replies = github
    replies.extend([(200, metadata()), (200, metadata(**changed))])
    _, _, _, reread = read_source(URL, use_pr_body=use_body)
    if reject:
        with pytest.raises(ValueError, match="changed during verification"):
            reread()
    else:
        reread()


@pytest.mark.parametrize("args,body,expected", [
    ([], "<!-- flow-proof:v1 broken -->", "invalid"),
    ([], "plain PR", "missing"),
    (["--pr-body"], "<!-- flow-proof:v1 broken -->", "missing"),
])
def test_verify_cli_selects_live_or_supplied_body(github, monkeypatch, tmp_path, capsys, args, body, expected):
    requests, replies = github
    pr = metadata(body=body)
    replies.append((200, pr))
    monkeypatch.setenv("FLOW_HOME", str(tmp_path / "no-flow-installation"))
    monkeypatch.delenv("FLOW_KEY", raising=False)
    if expected != "missing":
        replies.extend(policy_replies())
        monkeypatch.setenv("FLOW_KEY", base64.b64encode(bytes(range(32))).decode())
    replies.append((200, pr))
    monkeypatch.setattr(sys, "argv", ["flowd", "verify", "--repo", URL, *args])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO()))
    monkeypatch.setattr(os, "umask", lambda mode: 0o077)
    assert runpy.run_path(str(RUNNER))["main"]() == 0
    assert json.loads(capsys.readouterr().out) == {"head": HEAD, "status": expected}
    if expected == "missing":
        assert [path for path, _ in requests] == ["/repos/owner/base/pulls/42"] * 2


def test_verify_cli_explains_missing_local_source(github, monkeypatch, capsys):
    requests, _ = github
    monkeypatch.setattr(sys, "argv", ["flowd", "verify"])
    monkeypatch.setattr(os, "umask", lambda mode: 0o077)
    assert runpy.run_path(str(RUNNER))["main"]() == 2
    assert "receipt file or --pr-body" in capsys.readouterr().err
    assert not requests
