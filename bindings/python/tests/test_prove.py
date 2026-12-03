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
