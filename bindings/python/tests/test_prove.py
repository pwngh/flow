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

    def invoke(*args):
        return subprocess.run([sys.executable, "-I", str(RUNNER), *args, "--repo", str(repo)],
                              env=env, capture_output=True, text=True)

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
