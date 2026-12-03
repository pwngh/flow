"""Exercise the installed skill's setup helper against an ordinary Git repo."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

SKILLS = Path(__file__).resolve().parents[3] / "skills"
SETUP = SKILLS / "flow-setup" / "scripts" / "setup.py"
POLICY = {"checks": [{"name": "test", "argv": ["make", "test"]}]}


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    runner = tmp_path / "flowd.py"
    runner.write_bytes((SKILLS / "flow-prove" / "scripts" / "flowd.py").read_bytes())
    home = tmp_path / "private"
    return repo, runner, home


def apply(project, reviewers="team", bar="required", policy=None):
    repo, runner, home = project
    return subprocess.run(
        [sys.executable, str(SETUP), "--repo", str(repo), "--runner", str(runner),
         "--merge-bar", bar, "--reviewers", reviewers],
        input=json.dumps(POLICY if policy is None else policy),
        env={**os.environ, "FLOW_HOME": str(home)}, text=True, capture_output=True,
    )


def test_configure_twice_then_update(project):
    repo, source, home = project
    rules = repo / "AGENTS.md"
    rules.write_bytes(b"# Team rules\r\n\r\nRequire review.\r\n")
    (repo / "CLAUDE.md").symlink_to("AGENTS.md")
    first = apply(project)
    assert first.returncode == 0, first.stderr
    runner = Path(json.loads(first.stdout)["runner"])
    assert runner == home / "bin" / "flowd"
    assert "prove" in subprocess.check_output([str(runner), "--help"], text=True)
    policy = repo / ".flow" / "prove.json"
    assert json.loads(policy.read_text()) == POLICY
    original = rules.read_bytes()
    assert original.startswith(b"# Team rules\r\n\r\nRequire review.\r\n")
    assert b"Reviewers: team\r\n" in original
    assert (repo / "CLAUDE.md").is_symlink()

    second = apply(project)
    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["changed"] == []
    assert rules.read_bytes() == original

    source.write_bytes(source.read_bytes() + b"\n# test release 2\n")
    rules.write_bytes(original + b"\r\nAdditional local guidance.\r\n")
    updated = apply(project, "maintainer", "advisory")
    assert updated.returncode == 0, updated.stderr
    assert rules.read_bytes().endswith(b"\r\nAdditional local guidance.\r\n")
    assert b"Reviewers: maintainer" in rules.read_bytes()
    assert b"Reviewers: team" not in rules.read_bytes()
    assert runner.read_bytes().endswith(b"# test release 2\n")


def test_existing_native_cli_is_preserved(project):
    repo, _, home = project
    home.mkdir(mode=0o700)
    bin_dir = home / "bin"
    bin_dir.mkdir(mode=0o700)
    native = bin_dir / "flowd"
    native.write_bytes(b"existing native CLI")
    applied = apply(project)
    assert applied.returncode == 0, applied.stderr
    assert Path(json.loads(applied.stdout)["runner"]).name == "flowd-proof"
    assert native.read_bytes() == b"existing native CLI"
    assert (repo / "CLAUDE.md").is_file() and (repo / "AGENTS.md").is_file()


@pytest.mark.parametrize("policy", [
    {"checks": []},
    {"checks": [{"name": "test / lint", "argv": ["true"]}]},
    {"checks": [{"name": "test", "argv": ["true"]}, {"name": "TEST", "argv": ["true"]}]},
])
def test_invalid_policy_leaves_repo_untouched(project, policy):
    repo, _, _ = project
    refused = apply(project, policy=policy)
    assert refused.returncode != 0
    assert not (repo / ".flow").exists()
    assert not (repo / "AGENTS.md").exists()


def test_unrelated_symlink_is_preserved(project):
    repo, _, _ = project
    external = repo.parent / "shared-rules"
    external.write_text("Other rules")
    (repo / "CLAUDE.md").symlink_to(external)
    refused = apply(project)
    assert refused.returncode != 0
    assert external.read_text() == "Other rules"
    assert not (repo / "AGENTS.md").exists()


def test_setup_replaces_malformed_prior_policy_with_confirmed_checks(project):
    repo, _, _ = project
    folder = repo / ".flow"
    folder.mkdir()
    existing = folder / "prove.json"
    existing.write_text('{"checks": [], "checks": ' + json.dumps(POLICY["checks"]) + '}')
    result = apply(project)
    assert result.returncode == 0, result.stderr
    assert ".flow/prove.json" in json.loads(result.stdout)["changed"]
    assert existing.read_text().count('"checks"') == 1


@pytest.mark.parametrize("source", ["environment", "install"])
def test_setup_refuses_to_write_signing_key(project, monkeypatch, source):
    import base64

    repo, _, home = project
    key = os.urandom(32)
    encoded = base64.b64encode(key).decode()
    if source == "environment":
        monkeypatch.setenv("FLOW_KEY", encoded)
    else:
        monkeypatch.delenv("FLOW_KEY", raising=False)
        home.mkdir(mode=0o700)
        path = home / "key"
        path.write_bytes(key)
        path.chmod(0o600)
    result = apply(project, policy={"checks": [{"name": "smoke", "argv": ["example", encoded]}]})
    assert result.returncode == 2
    assert encoded not in result.stdout + result.stderr
    assert not (repo / ".flow/prove.json").exists()
    assert not (repo / "AGENTS.md").exists()
