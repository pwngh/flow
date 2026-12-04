"""End-to-end tests for the standalone skill runner, without a native build."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

RUNNER = Path(__file__).resolve().parents[3] / "skills/flow-prove/scripts/flowd.py"


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return result.stdout.decode().strip()


def commit_check(repo, *commands):
    checks = [{"name": name, "argv": argv} for name, argv in commands]
    (repo / ".flow/prove.json").write_text(json.dumps({"checks": checks}))
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Flow", "-c", "user.email=test@example.org",
        "commit", "-qm", "fixture")


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "tested repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / ".flow").mkdir()
    env = {**os.environ, "FLOW_HOME": str(tmp_path / "private home")}
    env.pop("FLOW_KEY", None)

    def invoke(*args, stdin=None):
        return subprocess.run([sys.executable, "-I", str(RUNNER), *args, "--repo", str(repo)],
                              env=env, capture_output=True, text=True, input=stdin)

    return repo, env, invoke


def test_real_snapshot_and_portable_verified_receipt(project, tmp_path):
    repo, env, invoke = project
    env["FLOW_KEY"] = base64.b64encode(bytes(range(32))).decode()
    (repo / "value").write_text("committed")
    script = ("import os, pathlib, sys; "
              "assert pathlib.Path('value').read_text() == 'committed'; "
              "assert not pathlib.Path('untracked').exists(); "
              "assert 'FLOW_KEY' not in os.environ; "
              "print('private-out'); print('private-err', file=sys.stderr)")
    commit_check(repo, ("tests", [sys.executable, "-c", script]))
    (repo / "value").write_text("dirty")
    (repo / "untracked").touch()
    # Read the committed policy even if the caller's local file was edited.
    (repo / ".flow/prove.json").write_text('{"checks":[]}')
    run = invoke("prove")
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["head"] == git(repo, "rev-parse", "HEAD")
    assert result["status"] == "passed"
    path = Path(result["receipt"])
    assert path.parent.joinpath("tests.stdout").read_text() == "private-out\n"
    assert path.parent.joinpath("tests.stderr").read_text() == "private-err\n"
    assert "private-out" not in path.read_text()
    assert not Path(env["FLOW_HOME"], "key").exists()
    assert invoke("verify", str(path), "--check-logs").returncode == 0
    path.parent.joinpath("tests.stdout").write_text("changed")
    assert invoke("verify", str(path), "--check-logs").returncode == 2
    copy = tmp_path / "uploaded.json"
    copy.write_bytes(path.read_bytes())
    assert invoke("verify", str(copy)).returncode == 0
    doc = json.loads(copy.read_bytes())
    doc["proof"]["checks"][0]["stdout_sha256"] = "0" * 64
    copy.write_text(json.dumps(doc))
    assert invoke("verify", str(copy)).returncode == 2
    env["FLOW_KEY"] = base64.b64encode(os.urandom(32)).decode()
    assert invoke("verify", str(path)).returncode == 2


def test_failure_and_missing_command_never_verify_as_passed(project):
    repo, _, invoke = project
    commit_check(repo, ("broken", [sys.executable, "-c", "raise SystemExit(23)"]),
                 ("missing", ["./missing"]))
    run = invoke("prove")
    assert run.returncode == 1, run.stderr
    path = Path(json.loads(run.stdout)["receipt"])
    checks = json.loads(path.read_bytes())["proof"]["checks"]
    assert [row["exit_code"] for row in checks] == [23, None]
    assert invoke("verify", str(path)).returncode == 1


def test_concurrent_first_runs_share_key_and_reject_stale_head(project):
    repo, env, invoke = project
    commit_check(repo, ("test", [sys.executable, "-c", "pass"]))
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(lambda _: invoke("prove"), range(2)))
    assert all(run.returncode == 0 for run in runs), [run.stderr for run in runs]
    paths = [json.loads(run.stdout)["receipt"] for run in runs]
    assert paths[0] != paths[1]
    key = Path(env["FLOW_HOME"], "key")
    assert len(key.read_bytes()) == 32
    assert key.stat().st_mode & 0o077 == 0
    for path in paths:
        assert invoke("verify", path).returncode == 0
    commit_check(repo, ("test2", [sys.executable, "-c", "pass"]))
    assert invoke("verify", paths[0]).returncode == 2


def test_malformed_committed_policy_and_key_stop_before_dispatch(project):
    repo, env, invoke = project
    commit_check(repo)
    assert invoke("prove").returncode == 2
    marker = repo / "ran"
    commit_check(repo, ("observe", [sys.executable, "-c",
                                   f"from pathlib import Path; Path({str(marker)!r}).touch()"]))
    env["FLOW_KEY"] = "not-a-valid-key"
    assert invoke("prove").returncode == 2
    assert not marker.exists()


def test_case_colliding_ids_and_unknown_policy_fields_are_refused(project):
    repo, _, invoke = project
    argv = [sys.executable, "-c", "pass"]
    commit_check(repo, ("test", argv), ("Test", argv))
    assert invoke("prove").returncode == 2
    (repo / ".flow/prove.json").write_text(json.dumps({
        "checks": [{"name": "test", "argv": argv}], "timeout": 3,
    }))
    git(repo, "-c", "user.name=Flow", "-c", "user.email=test@example.org",
        "commit", "-qam", "unknown policy field")
    assert invoke("prove").returncode == 2


@pytest.mark.parametrize("change", ["tracked", "head"])
def test_snapshot_drift_stops_checks_and_refuses_receipt(project, change):
    repo, env, invoke = project
    marker = repo / "next-check"
    (repo / "version.txt").write_text("first")
    commit_check(repo, ("initial", [sys.executable, "-c", "pass"]))
    if change == "tracked":
        mutate = [sys.executable, "-c", "from pathlib import Path; Path('version.txt').write_text('changed')"]
    else:
        mutate = ["git", "checkout", "--detach", "HEAD^"]
    commit_check(repo, ("mutate", mutate), ("later", [
        sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()",
    ]))
    run = invoke("prove")
    assert run.returncode == 2
    assert "after mutate" in run.stderr
    assert not list(Path(env["FLOW_HOME"]).rglob("receipt.json"))
    assert not marker.exists()


def test_dependency_outputs_survive_between_checks(project):
    repo, _, invoke = project
    commit_check(repo, ("prepare", [sys.executable, "-c", "open('build.out','w').write('ok')"]),
                 ("test", [sys.executable, "-c", "assert open('build.out').read()=='ok'"]))
    run = invoke("prove")
    assert run.returncode == 0, run.stderr
    assert not (repo / "build.out").exists()


def test_second_machine_verifies_only_with_matching_secret(project, tmp_path):
    repo, env, invoke = project
    commit_check(repo, ("test", [sys.executable, "-c", "print('ok')"]))
    first = invoke("prove")
    assert first.returncode == 0, first.stderr
    receipt = Path(json.loads(first.stdout)["receipt"])
    key = Path(env["FLOW_HOME"], "key").read_bytes()
    assert len(key) == 32
    env["FLOW_HOME"] = str(tmp_path / "teammate")
    missing = invoke("verify", str(receipt), "--check-logs")
    assert missing.returncode == 2
    assert "no Flow verification key" in missing.stderr
    assert not Path(env["FLOW_HOME"]).exists()
    env["FLOW_KEY"] = base64.b64encode(key).decode()
    assert invoke("verify", str(receipt)).returncode == 0
    assert not Path(env["FLOW_HOME"]).exists()
    assert env["FLOW_KEY"] not in receipt.read_text()
    assert env["FLOW_KEY"] not in (repo / ".flow/prove.json").read_text()
    env["FLOW_KEY"] = base64.b64encode(os.urandom(32)).decode()
    assert invoke("verify", str(receipt)).returncode == 2


def test_markdown_is_copyable_and_authenticates_private_output(project):
    import hashlib
    import re
    import runpy

    repo, env, invoke = project
    key = bytes(range(32))
    env["FLOW_KEY"] = base64.b64encode(key).decode()
    checks = (("test", ["git", "rev-parse", "HEAD"]),
              ("custom", ["echo", "--label", "custom value|quoted<", "--api-key", "secret-value"]))
    commit_check(repo, *checks)
    run = invoke("prove", "--format", "markdown")
    assert run.returncode == 0, run.stderr
    assert "git rev-parse HEAD" in run.stdout
    assert "custom value&#124;quoted&lt;" in run.stdout
    assert "secret-value" not in run.stdout
    assert "checks[1].argv" in run.stdout
    assert re.search(r"\| [0-9]+ ms \| 0 \|", run.stdout)
    local_receipt = Path(run.stderr.split("Local receipt: ")[1].strip())
    functions = runpy.run_path(str(RUNNER))
    extracted = functions["extract_pr_receipt"]("Other PR text.\n\n" + run.stdout)
    assert extracted == local_receipt.read_bytes()
    assert hashlib.sha256(extracted).hexdigest() in run.stdout
    assert "secret-value" not in extracted.decode()
    public_proof = json.loads(extracted)["proof"]
    assert all(type(row["duration_ms"]) is int and row["duration_ms"] >= 0
               for row in public_proof["checks"])
    assert functions["verify_receipt"](extracted, key, git(repo, "rev-parse", "HEAD"),
                                       (repo / ".flow/prove.json").read_bytes()) == "passed"
    marker = run.stdout.splitlines()[-1]
    for bad in (marker + "\n" + marker, "", marker[:-3], "<!-- flow-proof:v9 QQ== -->",
                "<!-- flow-proof:v1 * -->", "<!-- flow-proof:v1 " + "X" * 32772 + " -->"):
        with pytest.raises(ValueError):
            functions["extract_pr_receipt"](bad)


def test_markdown_keeps_failed_verdict(project):
    repo, _, invoke = project
    commit_check(repo, ("test", [sys.executable, "-c", "raise SystemExit(9)"]))
    run = invoke("prove", "--format", "markdown")
    assert run.returncode == 1
    assert "Flow proof failed" in run.stdout
    assert " ms | 9 |" in run.stdout
    assert run.stdout.splitlines()[-1].startswith("<!-- flow-proof:v1 ")


@pytest.mark.parametrize("exit_code,status", [(0, "passed"), (7, "failed")])
def test_pr_body_verdicts_are_read_only(project, tmp_path, exit_code, status):
    repo, _, invoke = project
    # Exclusive creation makes a second execution observable.
    marker = tmp_path / "first-run"
    program = f"open({str(marker)!r}, 'x').close(); raise SystemExit({exit_code})"
    commit_check(repo, ("test", [sys.executable, "-c", program]))
    head = git(repo, "rev-parse", "HEAD")
    run = invoke("prove", "--format", "markdown")
    assert run.returncode == int(exit_code != 0)
    marker.unlink()
    body = "## Summary\n\nReview attached.\n\n" + run.stdout + "\nEnd of request.\n"
    current = invoke("verify", "--pr-body", stdin=body)
    assert current.returncode == 0, current.stderr
    assert json.loads(current.stdout) == {"status": status, "head": head}
    commit_check(repo, ("new-test", ["echo", "new policy"]))
    stale = invoke("verify", "--pr-body", stdin=body)
    assert stale.returncode == 0, stale.stderr
    assert json.loads(stale.stdout) == {"status": "stale", "head": git(repo, "rev-parse", "HEAD"),
                                        "receiptHead": head}
    assert not marker.exists()


def test_pr_body_pins_git_for_each_offline_read(project, monkeypatch):
    from io import BytesIO
    import runpy
    import shutil

    repo, env, _ = project
    commit_check(repo, ("test", ["echo", "ok"]))
    monkeypatch.setenv("FLOW_KEY", base64.b64encode(bytes(range(32))).decode())
    runner = runpy.run_path(str(RUNNER))
    binary = str(Path(shutil.which("git")).resolve())
    original = subprocess.run
    commands = []

    def record(args, **kwargs):
        commands.append(args[-1])
        assert args[0] == binary
        assert kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == ""
        assert kwargs["env"]["GIT_OPTIONAL_LOCKS"] == "0"
        return original(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", record)
    def verify():
        return runner["verify_pr_body"](str(repo), Path(env["FLOW_HOME"]), BytesIO(b"<!-- flow-proof:? -->"))

    assert verify()["status"] == "invalid"
    assert commands[:2] == ["--show-toplevel", "HEAD^{commit}"]
    assert len(commands) == 3 and commands[2].endswith(":.flow/prove.json")
    commands.clear()
    for untrusted in ("bin/git", str(repo / "bin/git")):
        monkeypatch.setattr(shutil, "which", lambda name: untrusted)
        with pytest.raises(ValueError, match="trusted Git"):
            verify()
        assert not commands


def test_pr_body_invalid_never_reports_an_unauthenticated_head(project):
    import runpy

    repo, env, invoke = project
    key = bytes(range(32))
    env["FLOW_KEY"] = base64.b64encode(key).decode()
    commit_check(repo, ("test", ["echo", "ok"]))
    run = invoke("prove", "--format", "markdown")
    assert run.returncode == 0, run.stderr
    runner = runpy.run_path(str(RUNNER))
    doc = json.loads(runner["extract_pr_receipt"](run.stdout))
    head = doc["proof"]["head"]

    def modified_body(patch, *, sign):
        proof = {**doc["proof"], **patch}
        mac = runner["seal"](key, proof) if sign else doc["hmac_sha256"]
        return runner["receipt_marker"](runner["canonical"]({"proof": proof, "hmac_sha256": mac}))

    for body in ("", "a green check in prose"):
        missing = invoke("verify", "--pr-body", stdin=body)
        assert missing.returncode == 0, missing.stderr
        assert json.loads(missing.stdout) == {"status": "missing", "head": head}
    for body in ("<!-- flow-proof:v1 ?? -->", run.stdout + run.stdout,
                 modified_body({"head": "f" * 40}, sign=False),
                 modified_body({"head": "invalid object ID"}, sign=True),
                 modified_body({"head": "f" * 40, "checks": []}, sign=True),
                 modified_body({"head": "f" * 40, "checks": [{"name": "test"}]}, sign=True),
                 modified_body({"head": "f" * 40, "policy_sha256": "bad"}, sign=True),
                 modified_body({"head": "f" * 40, "status": "failed"}, sign=True),
                 modified_body({"status": "failed"}, sign=True)):
        result = invoke("verify", "--pr-body", stdin=body)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {"status": "invalid", "head": head}
    env["FLOW_KEY"] = base64.b64encode(os.urandom(32)).decode()
    wrong_key = invoke("verify", "--pr-body", stdin=run.stdout)
    assert wrong_key.returncode == 0
    assert json.loads(wrong_key.stdout) == {"status": "invalid", "head": head}


def test_remote_verification_reads_selected_body_and_revalidates(project, monkeypatch):
    from io import BytesIO
    import runpy

    repo, env, invoke = project
    key = base64.b64encode(bytes(range(32))).decode()
    env["FLOW_KEY"] = key
    monkeypatch.setenv("FLOW_KEY", key)
    commit_check(repo, ("test", ["echo", "ok"]))
    run = invoke("prove", "--format", "markdown")
    assert run.returncode == 0, run.stderr
    verify = runpy.run_path(str(RUNNER))["verify_pr_body"]
    url = "https://github.com/example/project/pull/42"
    head = git(repo, "rev-parse", "HEAD")
    policy = (repo / ".flow/prove.json").read_bytes()
    reads = []

    def load(source, *, use_pr_body):
        assert source == url
        reads.append(use_pr_body)
        return head, lambda: policy, run.stdout, lambda: reads.append("revalidated")

    monkeypatch.setitem(verify.__globals__, "read_github_source", load)
    home = Path(env["FLOW_HOME"])
    assert verify(url, home) == {"status": "passed", "head": head}
    assert verify(url, home, BytesIO()) == {"status": "missing", "head": head}
    assert reads == [True, "revalidated", False, "revalidated"]

    def moved():
        raise ValueError("pull request head changed")

    monkeypatch.setitem(verify.__globals__, "read_github_source",
                        lambda *args, **kwargs: (head, lambda: policy, run.stdout, moved))
    with pytest.raises(ValueError, match="pull request head changed"):
        verify(url, home)
    with pytest.raises(ValueError, match="local checkout"):
        verify(str(repo), home)


def test_pr_body_distinguishes_unusable_local_configuration(project):
    repo, env, invoke = project
    git(repo, "-c", "user.name=Flow", "-c", "user.email=test@example.org",
        "commit", "--allow-empty", "-qm", "unconfigured project")
    missing = invoke("verify", "--pr-body", stdin="no receipt")
    assert json.loads(missing.stdout) == {"status": "missing", "head": git(repo, "rev-parse", "HEAD")}
    marker = "<!-- flow-proof:v1 broken -->"
    missing_key = invoke("verify", "--pr-body", stdin=marker)
    assert missing_key.returncode == 2 and not missing_key.stdout
    assert "no Flow verification key" in missing_key.stderr
    assert not Path(env["FLOW_HOME"]).exists()
    env["FLOW_KEY"] = base64.b64encode(bytes(range(32))).decode()
    commit_check(repo)  # committed policy is present but unusable
    invalid_policy = invoke("verify", "--pr-body", stdin=marker)
    assert invalid_policy.returncode == 2 and not invalid_policy.stdout
    assert "nonempty checks" in invalid_policy.stderr


def test_signing_key_in_committed_settings_is_rejected_without_echo(project):
    repo, env, invoke = project
    key = b"abcdefgh" * 4
    env["FLOW_KEY"] = base64.b64encode(key).decode()
    for name, argument in [(key.hex(), "ok"), ("test", env["FLOW_KEY"]),
                           ("test", key.decode()), ("test", env["FLOW_KEY"].rstrip("="))]:
        commit_check(repo, (name, ["echo", argument]))
        run = invoke("prove", "--format", "markdown")
        assert run.returncode == 2
        assert "signing key appears" in run.stderr
        assert key.hex() not in run.stderr + run.stdout
        assert key.decode() not in run.stderr + run.stdout
        assert env["FLOW_KEY"].rstrip("=") not in run.stderr + run.stdout
        assert not list(Path(env["FLOW_HOME"]).rglob("receipt.json"))



def test_doctor_ready_initializes_private_key_once_with_no_check_execution(project):
    repo, env, invoke = project
    marker = repo / "unexpected-check"
    commit_check(repo, ("check", [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"]))
    first = invoke("doctor")
    assert first.returncode == 0, first.stdout + first.stderr
    checks = json.loads(first.stdout)["checks"]
    assert checks["policy"] == {"working": "valid", "committed": "valid", "status": "ready"}
    assert checks["signing_key"]["initialized"]
    assert checks["repository"]["clean"]
    key_file = Path(env["FLOW_HOME"]) / "key"
    key = key_file.read_bytes()
    assert len(key) == 32 and key_file.stat().st_mode & 0o077 == 0
    assert not marker.exists()
    (repo / "untracked").touch()
    second = invoke("doctor")
    assert second.returncode == 0
    again = json.loads(second.stdout)["checks"]
    assert again["signing_key"] == {"status": "ready", "source": "install_key"}
    assert again["repository"]["untracked_files"] == 1 and not again["repository"]["clean"]
    assert key_file.read_bytes() == key
    assert base64.b64encode(key).decode() not in first.stdout + second.stdout


def test_doctor_unborn_missing_invalid_and_pending_policy(project):
    repo, env, invoke = project
    env["FLOW_KEY"] = base64.b64encode(os.urandom(32)).decode()
    assert not Path(env["FLOW_HOME"]).exists()
    initial = invoke("doctor")
    result = json.loads(initial.stdout)
    assert initial.returncode == 2 and result["checks"]["repository"]["status"] == "unborn"
    assert result["checks"]["policy"]["status"] == "missing"
    policy = repo / ".flow/prove.json"
    policy.write_text('{"checks":[{"name":"code","argv":["false"]}]}')
    pending = invoke("doctor")
    assert pending.returncode == 1
    assert json.loads(pending.stdout)["status"] == "pending_commit"
    assert not Path(env["FLOW_HOME"]).exists()
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Flow", "-c", "user.email=test@example.org", "commit", "-qm", "policy")
    policy.write_text('{"checks":42}')
    bad = invoke("doctor")
    assert bad.returncode == 2
    assert json.loads(bad.stdout)["checks"]["policy"]["committed"] == "valid"
    policy.write_text('{"checks":[{"name":"fixed","argv":["true"]}]}')
    pending = invoke("doctor")
    assert pending.returncode == 1 and json.loads(pending.stdout)["checks"]["repository"]["tracked_changes"] == 1


def test_doctor_refuses_unsafe_key_locations_and_reports_opaque_errors(project, tmp_path):
    repo, env, invoke = project
    commit_check(repo, ("example", ["false"]))
    other_repo = tmp_path / "other"
    git(tmp_path, "init", "-q", str(other_repo))
    for home in [repo / ".private", other_repo / ".private"]:
        env["FLOW_HOME"] = str(home)
        probe = invoke("doctor")
        assert probe.returncode == 2 and json.loads(probe.stdout)["checks"]["flow_home"]["status"] == "unsafe"
        assert invoke("prove").returncode == 2
        assert not home.exists()
    home = tmp_path / "private"
    home.mkdir(mode=0o700)
    fake = tmp_path / "symlink"
    fake.symlink_to(home, target_is_directory=True)
    env["FLOW_HOME"] = str(fake / "subdirectory")
    assert invoke("doctor").returncode == 2 and not (home / "subdirectory").exists()
    env["FLOW_HOME"] = str(home)
    secret = "never-print-this-" * 2
    (home / "key").write_text(secret)
    (home / "key").chmod(0o644)
    probe = invoke("doctor")
    assert probe.returncode == 2 and secret not in probe.stdout + probe.stderr
    assert json.loads(probe.stdout)["checks"]["signing_key"]["status"] == "unsafe"
    (home / "key").chmod(0o400)
    assert json.loads(invoke("doctor").stdout)["checks"]["signing_key"]["status"] == "unsafe"
    (home / "key").unlink()
    env["FLOW_KEY"] = secret
    probe = invoke("doctor")
    assert probe.returncode == 2 and secret not in probe.stdout + probe.stderr
    assert not (home / "key").exists()


def test_doctor_discovers_project_skills_and_does_not_use_project_executables(project):
    repo, env, invoke = project
    commit_check(repo, ("test", ["false"]))
    skill = repo / ".agents/skills/flow-prove"
    (skill / "scripts").mkdir(parents=True)
    (skill / "scripts/flowd.py").touch()
    (skill / "SKILL.md").touch()
    env["FLOW_CLI_ENTRYPOINT"] = "npx"
    report = json.loads(invoke("doctor").stdout)
    assert report["checks"]["skills"]["codex"]["flow-prove"] == "installed"
    assert report["checks"]["runner"]["entrypoint"] == "npx"
    fake = repo / "git"
    sentinel = repo / "git-ran"
    fake.write_text(f"#!/bin/sh\ntouch '{sentinel}'\n")
    fake.chmod(0o755)
    env["PATH"] = str(repo) + os.pathsep + env["PATH"]
    probe = invoke("doctor")
    assert probe.returncode == 2
    assert json.loads(probe.stdout)["checks"]["git"]["status"] == "unsafe" and not sentinel.exists()


def test_doctor_equates_valid_worktree_policy_with_committed_crlf_normalization(project):
    repo, _, invoke = project
    (repo / ".gitattributes").write_text(".flow/prove.json text eol=crlf\n")
    commit_check(repo, ("test", ["git", "rev-parse", "HEAD"]))
    policy = repo / ".flow/prove.json"
    # Create an actual clean filtered checkout with CRLF locally and LF in Git.
    doc = json.loads(policy.read_bytes())
    policy.write_bytes((json.dumps(doc, indent=2) + "\n").encode().replace(b"\n", b"\r\n"))
    git(repo, "-c", "user.name=Flow", "-c", "user.email=test@example.org", "commit", "-qam", "format")
    assert b"\r\n" in policy.read_bytes()
    assert "\r" not in git(repo, "show", "HEAD:.flow/prove.json")
    assert not git(repo, "status", "--porcelain")
    result = invoke("doctor")
    assert result.returncode == 0, result.stdout
    assert json.loads(result.stdout)["checks"]["policy"]["status"] == "ready"
    proof = invoke("prove")
    assert proof.returncode == 0, proof.stderr
    import hashlib
    head_blob = subprocess.check_output(["git", "-C", str(repo), "show", "HEAD:.flow/prove.json"])
    receipt = json.loads(Path(json.loads(proof.stdout)["receipt"]).read_bytes())["proof"]
    assert receipt["policy_sha256"] == hashlib.sha256(head_blob).hexdigest()


def test_doctor_rejects_uncreatable_flow_home_with_env_key(project, tmp_path):
    repo, env, invoke = project
    commit_check(repo, ("test", ["true"]))
    parent = tmp_path / "file"
    parent.write_bytes(b"sentinel")
    env["FLOW_HOME"] = str(parent / "missing" / "home")
    env["FLOW_KEY"] = base64.b64encode(os.urandom(32)).decode()
    result = invoke("doctor")
    assert result.returncode == 2, result.stdout
    assert json.loads(result.stdout)["checks"]["flow_home"]["status"] != "ready"
    assert parent.read_bytes() == b"sentinel"


def test_doctor_and_prove_prefer_flow_key_over_unused_install_key(project):
    repo, env, invoke = project
    commit_check(repo, ("test", ["true"]))
    home = Path(env["FLOW_HOME"])
    home.mkdir(mode=0o700)
    unused = home / "key"
    unused.write_bytes(b"unused local key")
    unused.chmod(0o644)
    env["FLOW_KEY"] = base64.b64encode(os.urandom(32)).decode()
    result = invoke("doctor")
    assert result.returncode == 0, result.stdout
    assert json.loads(result.stdout)["checks"]["signing_key"] == {"status": "ready", "source": "FLOW_KEY"}
    assert invoke("prove").returncode == 0
    assert unused.read_bytes() == b"unused local key"
