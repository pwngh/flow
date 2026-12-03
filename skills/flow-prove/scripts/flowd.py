#!/usr/bin/env python3
"""Flow's standalone proof commands. Requires Python 3.10+ and Git."""
import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile

POLICY = ".flow/prove.json"
SCHEMA = "flow.proof.v1"
DOMAIN = b"flow.proof.v1\0"
CHECK_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def unique_fields(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON field")
        value[key] = item
    return value


def decode(data):
    return json.loads(data, object_pairs_hook=unique_fields)


def git(repo, *args):
    # A parent Git process (e.g. a hook) can export GIT_DIR / GIT_INDEX_FILE.
    # Always address the repository named here and disable checkout hooks.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "FLOW_KEY"}
    result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, env=env)
    if result.returncode:
        raise ValueError("git " + args[0] + " failed: " +
                         result.stderr.decode(errors="replace").strip())
    return result.stdout


def repo_head(repo):
    root = Path(os.fsdecode(git(repo, "rev-parse", "--show-toplevel")).rstrip("\n"))
    return root, git(root, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()


def parse_policy(data):
    policy = decode(data)
    if not isinstance(policy, dict) or set(policy) != {"checks"}:
        raise ValueError(f"{POLICY} must be an object containing only checks")
    checks = policy["checks"]
    if not isinstance(checks, list) or not checks:
        raise ValueError(f"{POLICY} needs a nonempty checks list")
    seen = set()
    for check in checks:
        if not isinstance(check, dict) or set(check) != {"name", "argv"}:
            raise ValueError("each check must contain name and argv")
        name, argv = check["name"], check["argv"]
        if not isinstance(name, str) or not CHECK_NAME.fullmatch(name) or name.casefold() in seen:
            raise ValueError("check names must be unique identifiers of 1–80 characters")
        if (not isinstance(argv, list) or not argv or
                not all(isinstance(arg, str) and "\0" not in arg for arg in argv) or not argv[0]):
            raise ValueError(f"{name}: argv must be a nonempty list of command arguments")
        seen.add(name.casefold())
    return checks


def policy_for(repo, head):
    data = git(repo, "show", f"{head}:{POLICY}")
    return digest(data), parse_policy(data)


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = path.lstat().st_mode
    if not stat.S_ISDIR(mode) or mode & 0o077:
        raise ValueError(f"{path} must be a private directory (mode 0700)")


def proof_key(home, create):
    if "FLOW_KEY" in os.environ:
        key = base64.b64decode(os.environ["FLOW_KEY"], validate=True)
    else:
        path = home / "key"
        if create and not path.exists():
            # Publish only a complete key. Two simultaneous first runs agree on
            # the winner, and a crash during generation cannot leave a short key.
            with tempfile.NamedTemporaryFile(dir=home, prefix=".key-") as staged:
                staged.write(secrets.token_bytes(32))
                staged.flush()
                os.fsync(staged.fileno())
                try:
                    os.link(staged.name, path)
                except FileExistsError:
                    pass
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError(f"{path} must be a private regular file (mode 0600)")
        key = path.read_bytes()
    if len(key) != 32:
        raise ValueError("expected a 32-byte Flow key (base64 in FLOW_KEY, raw in the key file)")
    return key


def seal(key, proof):
    return hmac.new(key, DOMAIN + canonical(proof), hashlib.sha256).hexdigest()


def observe(check, snapshot, artifact, env):
    name, argv = check["name"], check["argv"]
    out, err = artifact / f"{name}.stdout", artifact / f"{name}.stderr"
    with out.open("xb") as stdout, err.open("xb") as stderr:
        try:
            process = subprocess.run(argv, cwd=snapshot, env=env, stdin=subprocess.DEVNULL,
                                     stdout=stdout, stderr=stderr)
            code = process.returncode
        except OSError as exc:
            stderr.write(f"Flow could not start the command: {exc}\n".encode(errors="replace"))
            code = None
    return {"name": name, "argv_sha256": digest(canonical(argv)), "exit_code": code,
            "stdout_sha256": file_digest(out), "stderr_sha256": file_digest(err)}


def check_snapshot(snapshot, head, context):
    if (repo_head(snapshot)[1] != head or
            git(snapshot, "status", "--porcelain=v1", "--untracked-files=no",
                "--ignore-submodules=none")):
        raise ValueError(f"{context}: snapshot HEAD or tracked files changed; receipt refused")


def prove(repo, home):
    root, head = repo_head(repo)
    policy_hash, checks = policy_for(root, head)
    if home.resolve().is_relative_to(root.resolve()):
        raise ValueError("set FLOW_HOME to a private directory outside the source repository")
    private_dir(home)
    key = proof_key(home, create=True)
    runs = home / "proofs"
    private_dir(runs)
    artifact = Path(tempfile.mkdtemp(prefix="run-", dir=runs))
    receipt = artifact / "receipt.json"
    check_env = {k: v for k, v in os.environ.items()
                 if k not in ("FLOW_KEY", "FLOW_HOME") and not k.startswith("GIT_")}
    # Every run starts from committed files, including when the caller has
    # staged changes, dirty tracked files or a pre-existing dependency tree.
    with tempfile.TemporaryDirectory(prefix="flow-checkout-") as tmp:
        snapshot = Path(tmp) / "repo"
        git(tmp, "clone", "--no-checkout", "--no-hardlinks", "--", str(root), str(snapshot))
        git(snapshot, "checkout", "--detach", head)
        check_snapshot(snapshot, head, "checkout")
        results = []
        for check in checks:
            results.append(observe(check, snapshot, artifact, check_env))
            check_snapshot(snapshot, head, f"after {check['name']} (logs in {artifact})")
    passed = all(row["exit_code"] == 0 for row in results)
    status = "passed" if passed else "failed"
    proof = {"schema": SCHEMA, "run_id": artifact.name, "head": head, "policy_sha256": policy_hash,
             "checks": results, "status": status}
    # The per-step records and their captured stream digests form the signed
    # trace. The public receipt excludes local paths, command args and logs.
    document = {"proof": proof, "hmac_sha256": seal(key, proof)}
    stage = receipt.with_suffix(".tmp")
    with stage.open("xb") as stream:
        stream.write(canonical(document) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stage, receipt)
    successes = sum(row["exit_code"] == 0 for row in results)
    summary = f"Flow proof {status} for `{head}` ({successes}/{len(checks)} checks passed)."
    return {"status": status, "head": head, "receipt": str(receipt), "pr_summary": summary}, int(not passed)


def verify(repo, home, receipt, check_logs):
    document = decode(receipt.read_bytes())
    if not isinstance(document, dict) or set(document) != {"proof", "hmac_sha256"}:
        raise ValueError("invalid receipt envelope")
    proof, mac = document["proof"], document["hmac_sha256"]
    if (not isinstance(proof, dict) or proof.get("schema") != SCHEMA or
            not isinstance(mac, str) or not re.fullmatch("[0-9a-f]{64}", mac) or
            not hmac.compare_digest(mac, seal(proof_key(home, create=False), proof))):
        raise ValueError("invalid receipt schema or HMAC")
    root, head = repo_head(repo)
    if proof.get("head") != head:
        raise ValueError("receipt HEAD differs from current Git HEAD")
    policy_hash, checks = policy_for(root, head)
    results = proof.get("checks")
    if (proof.get("policy_sha256") != policy_hash or not isinstance(results, list) or
            len(checks) != len(results)):
        raise ValueError("receipt differs from committed proof policy")
    for spec, row in zip(checks, results):
        if (not isinstance(row, dict) or row.get("name") != spec["name"] or
                row.get("argv_sha256") != digest(canonical(spec["argv"]))):
            raise ValueError("recorded checks differ from committed proof policy")
        for kind in ("stdout", "stderr"):
            recorded = row.get(kind + "_sha256")
            if not isinstance(recorded, str) or not re.fullmatch("[0-9a-f]{64}", recorded):
                raise ValueError("invalid capture digest")
            if check_logs and file_digest(receipt.parent / (spec["name"] + "." + kind)) != recorded:
                raise ValueError("captured output differs from receipt")
        code = row.get("exit_code")
        if "exit_code" not in row or (code is not None and type(code) is not int):
            raise ValueError("invalid check exit code")
    passed = all(row["exit_code"] == 0 for row in results)
    status = "passed" if passed else "failed"
    if proof.get("status") != status:
        raise ValueError("receipt status disagrees with observed exit codes")
    return {"status": status, "head": head, "receipt": str(receipt)}, int(not passed)


def main():
    parser = argparse.ArgumentParser(prog="flowd", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("prove", help="run committed verification checks and seal a receipt")
    run.add_argument("--repo", type=Path, default=Path.cwd())
    read = commands.add_parser("verify", help="verify a signed receipt for the current commit")
    read.add_argument("receipt", type=Path)
    read.add_argument("--repo", type=Path, default=Path.cwd())
    read.add_argument("--check-logs", action="store_true", help="also hash the adjacent private captures")
    args = parser.parse_args()
    home = Path(os.environ.get("FLOW_HOME") or Path.home() / ".flow").expanduser().absolute()
    os.umask(0o077)
    try:
        if args.command == "prove":
            result, code = prove(args.repo, home)
        else:
            result, code = verify(args.repo, home, args.receipt, args.check_logs)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"flowd {args.command}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
