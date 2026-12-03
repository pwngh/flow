#!/usr/bin/env python3
"""Flow's standalone proof commands. Requires Python 3.10+ and Git."""
import argparse
import base64
import hashlib
import hmac
import html
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import subprocess
import sys
import tempfile
import time

POLICY = ".flow/prove.json"
SCHEMA = "flow.proof.v1"
DOMAIN = b"flow.proof.v1\0"
MAX_PR_RECEIPT_BYTES = 24 * 1024
MARKER = "<!-- flow-proof:v1 "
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
            raise ValueError("argv must be a nonempty list of command arguments")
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
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            raise ValueError("no Flow verification key available; supply the signer's "
                             "32-byte key as base64 in FLOW_KEY through your secret manager") from None
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError(f"{path} must be a private regular file (mode 0600)")
        key = path.read_bytes()
    if len(key) != 32:
        raise ValueError("expected a 32-byte Flow key (base64 in FLOW_KEY, raw in the key file)")
    return key


def reject_signing_key(key, text_values):
    """Refuse to persist public configuration or evidence containing the signing key."""
    encodings = {key.hex(), key.hex().upper()}
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        text = encode(key).decode("ascii")
        encodings.update((text, text.rstrip("=")))
    try:
        encodings.add(key.decode("utf-8"))
    except UnicodeDecodeError:
        pass
    if any(secret in value for value in text_values for secret in encodings):
        raise ValueError("signing key appears in project settings; remove it and rotate the key")


def seal(key, proof):
    return hmac.new(key, DOMAIN + canonical(proof), hashlib.sha256).hexdigest()


def observe(check, snapshot, artifact, env):
    name, argv = check["name"], check["argv"]
    out, err = artifact / f"{name}.stdout", artifact / f"{name}.stderr"
    started = time.monotonic_ns()
    with out.open("xb") as stdout, err.open("xb") as stderr:
        try:
            process = subprocess.run(argv, cwd=snapshot, env=env, stdin=subprocess.DEVNULL,
                                     stdout=stdout, stderr=stderr)
            code = process.returncode
        except OSError as exc:
            stderr.write(f"Flow could not start the command: {exc}\n".encode(errors="replace"))
            code = None
    duration_ms = (time.monotonic_ns() - started) // 1_000_000
    return {"name": name, "argv_sha256": digest(canonical(argv)), "exit_code": code,
            "duration_ms": duration_ms,
            "stdout_sha256": file_digest(out), "stderr_sha256": file_digest(err)}


def check_snapshot(snapshot, head, context):
    if (repo_head(snapshot)[1] != head or
            git(snapshot, "status", "--porcelain=v1", "--untracked-files=no",
                "--ignore-submodules=none")):
        raise ValueError(f"{context}: snapshot HEAD or tracked files changed; receipt refused")


def prove(repo, home, *, markdown=False):
    root, head = repo_head(repo)
    policy_hash, checks = policy_for(root, head)
    if home.resolve().is_relative_to(root.resolve()):
        raise ValueError("set FLOW_HOME to a private directory outside the source repository")
    private_dir(home)
    key = proof_key(home, create=True)
    for check in checks:
        reject_signing_key(key, [check["name"], *check["argv"]])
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
    data = canonical(document) + b"\n"
    stage = receipt.with_suffix(".tmp")
    with stage.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stage, receipt)
    successes = sum(row["exit_code"] == 0 for row in results)
    summary = f"Flow proof {status} for `{head}` ({successes}/{len(checks)} checks passed)."
    if markdown:
        print(f"Local receipt: {receipt}", file=sys.stderr)
        return markdown_result(summary, data, proof, checks), int(not passed)
    return {"status": status, "head": head, "receipt": str(receipt), "pr_summary": summary}, int(not passed)


# PR bodies are public and include commands in addition to the signed digests.
# Omit credentials, environment secrets and opaque inline programs. A reviewer
# can resolve every omitted argument in the exact committed policy.
SENSITIVE_NAME = re.compile(
    r"token|secret|pass(?:word|wd|phrase)?|api[-_]?key|private[-_]?key|"
    r"access[-_]?key|auth(?:orization)?|credential|cookie|(?:^|[-_])key$", re.I)
CREDENTIAL = re.compile(
    r"(?:https?://[^/\s]*@|(?:^|[?&])(?:signature|sig|access_token)=|"
    r"gh[pousr]_|github_pat_|sk-(?:[a-zA-Z0-9_-]{12,})|AKIA[A-Z0-9]{16}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|Bearer\s+)", re.I)


def display_command(argv, index, secret_values):
    safe = []
    omitted = False
    hide_next = False
    for arg in argv:
        label, equals, _ = arg.partition("=")
        option = label.startswith("-") and SENSITIVE_NAME.search(label)
        inline = label in {"-c", "-e", "--eval", "--command", "--header", "-H",
                           "--user", "-u", "--data", "-d", "--data-raw"}
        sensitive = (hide_next or CREDENTIAL.search(arg)
                     or any(value in arg for value in secret_values)
                     or (equals and (inline or SENSITIVE_NAME.search(label)))
                     or any(ord(c) < 32 or ord(c) == 127 for c in arg))
        if sensitive:
            safe.append("[omitted]")
            omitted = True
        else:
            safe.append(arg)
        hide_next = bool((option or inline) and not equals)
    # Quote each argv as shell data and escape it for a Markdown table.
    command = html.escape(shlex.join(safe)).replace("|", "&#124;")
    if omitted or len(command) > 300:
        ref = f"<code>{POLICY} checks[{index}].argv</code>"
        return f"<code>{command}</code> · {ref}" if len(command) <= 300 else ref
    return f"<code>{command}</code>"


def receipt_marker(data):
    if len(data) > MAX_PR_RECEIPT_BYTES:
        raise ValueError("receipt exceeds the 24 KiB PR limit")
    return MARKER + base64.b64encode(data).decode("ascii") + " -->"


def extract_pr_receipt(body):
    lines = [line for line in body.splitlines() if "<!-- flow-proof:" in line]
    if len(lines) != 1 or not lines[0].startswith(MARKER) or not lines[0].endswith(" -->"):
        raise ValueError("expected one complete Flow receipt marker in the PR body")
    payload = lines[0][len(MARKER):-4]
    if not payload or len(payload) > 4 * ((MAX_PR_RECEIPT_BYTES + 2) // 3):
        raise ValueError("empty or oversized Flow receipt")
    try:
        data = base64.b64decode(payload, validate=True)
    except ValueError:
        raise ValueError("invalid base64 in Flow receipt") from None
    if receipt_marker(data) != lines[0]:
        raise ValueError("noncanonical Flow receipt marker")
    return data


def markdown_result(summary, data, proof, checks):
    secrets_in_env = [value for name, value in os.environ.items()
                      if SENSITIVE_NAME.search(name) and value]
    lines = ["### Flow proof", "", summary, "",
             "| Check | Command | Duration | Exit |", "|---|---|---:|---:|"]
    for index, (spec, row) in enumerate(zip(checks, proof["checks"])):
        cmd = display_command(spec["argv"], index, secrets_in_env)
        code = row["exit_code"] if row["exit_code"] is not None else "could not start"
        lines.append(f"| `{row['name']}` | {cmd} | {row['duration_ms']} ms | {code} |")
    lines.extend(("", f"Receipt SHA-256: `{digest(data)}`", "", receipt_marker(data)))
    return "\n".join(lines)


def verify_receipt(data, key, head, policy, *, logs_dir=None):
    """Authenticate a receipt against the expected commit and policy bytes."""
    document = decode(data)
    if not isinstance(document, dict) or set(document) != {"proof", "hmac_sha256"}:
        raise ValueError("invalid receipt envelope")
    proof, mac = document["proof"], document["hmac_sha256"]
    if (not isinstance(proof, dict) or proof.get("schema") != SCHEMA or
            not isinstance(mac, str) or not re.fullmatch("[0-9a-f]{64}", mac) or
            not hmac.compare_digest(mac, seal(key, proof))):
        raise ValueError("invalid receipt schema or HMAC")
    if proof.get("head") != head:
        raise ValueError("receipt HEAD differs from current Git HEAD")
    checks = parse_policy(policy)
    results = proof.get("checks")
    if (proof.get("policy_sha256") != digest(policy) or not isinstance(results, list) or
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
            if logs_dir is not None and file_digest(logs_dir / (spec["name"] + "." + kind)) != recorded:
                raise ValueError("captured output differs from receipt")
        if "duration_ms" in row and (type(row["duration_ms"]) is not int or row["duration_ms"] < 0):
            raise ValueError("invalid check duration")
        code = row.get("exit_code")
        if "exit_code" not in row or (code is not None and type(code) is not int):
            raise ValueError("invalid check exit code")
    passed = all(row["exit_code"] == 0 for row in results)
    status = "passed" if passed else "failed"
    if proof.get("status") != status:
        raise ValueError("receipt status disagrees with observed exit codes")
    return status


def verify(repo, home, receipt, check_logs):
    key = proof_key(home, create=False)
    root, head = repo_head(repo)
    policy = git(root, "show", f"{head}:{POLICY}")
    status = verify_receipt(receipt.read_bytes(), key, head, policy,
                            logs_dir=receipt.parent if check_logs else None)
    return {"status": status, "head": head, "receipt": str(receipt)}, int(status != "passed")


def main():
    parser = argparse.ArgumentParser(prog="flowd", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("prove", help="run committed verification checks and seal a receipt")
    run.add_argument("--repo", type=Path, default=Path.cwd())
    run.add_argument("--format", choices=("json", "markdown"), default="json",
                     help="emit JSON or a ready-to-paste PR body block")
    read = commands.add_parser("verify", help="verify a signed receipt for the current commit")
    read.add_argument("receipt", type=Path)
    read.add_argument("--repo", type=Path, default=Path.cwd())
    read.add_argument("--check-logs", action="store_true", help="also hash the adjacent private captures")
    args = parser.parse_args()
    home = Path(os.environ.get("FLOW_HOME") or Path.home() / ".flow").expanduser().absolute()
    os.umask(0o077)
    try:
        if args.command == "prove":
            result, code = prove(args.repo, home, markdown=args.format == "markdown")
        else:
            result, code = verify(args.repo, home, args.receipt, args.check_logs)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"flowd {args.command}: {exc}", file=sys.stderr)
        return 2
    print(result if isinstance(result, str) else json.dumps(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
