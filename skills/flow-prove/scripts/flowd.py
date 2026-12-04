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
import shutil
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


def trusted_git(repo):
    binary = shutil.which("git")
    if not binary:
        raise FileNotFoundError("Install Git and add it to PATH.")
    where = Path(repo).resolve()
    project = next((p for p in (where, *where.parents) if (p / ".git").exists()), where)
    candidate = Path(binary)
    resolved = candidate.resolve()
    if (not candidate.is_absolute() or candidate.is_relative_to(project)
            or candidate.parent.resolve().is_relative_to(project) or resolved.is_relative_to(project)):
        raise ValueError("Put a trusted Git installation before the project on PATH.")
    return str(resolved)


def git(repo, *args, offline=False, binary="git"):
    # A parent Git process (e.g. a hook) can export GIT_DIR / GIT_INDEX_FILE.
    # Always address the repository named here and disable checkout hooks.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "FLOW_KEY"}
    if offline:
        env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_OPTIONAL_LOCKS="0")
    result = subprocess.run([binary, "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, env=env)
    if result.returncode:
        raise ValueError("git " + args[0] + " failed: " +
                         result.stderr.decode(errors="replace").strip())
    return result.stdout


def repo_head(repo, *, offline=False, binary="git"):
    top = git(repo, "rev-parse", "--show-toplevel", offline=offline, binary=binary)
    root = Path(os.fsdecode(top).rstrip("\n"))
    sha = git(root, "rev-parse", "--verify", "HEAD^{commit}", offline=offline, binary=binary)
    return root, sha.decode("ascii").strip()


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


def check_home_location(home, root):
    for parent in (home, *home.parents):
        if parent.is_symlink() and not (parent in (Path("/tmp"), Path("/var")) and parent.lstat().st_uid == 0):
            raise ValueError("choose a FLOW_HOME without symlinked components")
        if (parent == root or parent.name == ".git" or os.path.lexists(parent / ".git") or
                ((parent / "HEAD").is_file() and (parent / "objects").is_dir())):
            raise ValueError("set FLOW_HOME outside all Git repositories")


def prove(repo, home, *, markdown=False):
    root, head = repo_head(repo)
    policy_hash, checks = policy_for(root, head)
    check_home_location(home, root)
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


class StaleReceipt(ValueError):
    """The key authenticated a receipt for a different commit."""

    def __init__(self, receipt_head):
        super().__init__("receipt HEAD differs from current Git HEAD")
        self.receipt_head = receipt_head


def valid_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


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
    receipt_head = proof.get("head")
    if not isinstance(receipt_head, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", receipt_head):
        raise ValueError("invalid receipt HEAD")
    results = proof.get("checks")
    if (not isinstance(proof.get("run_id"), str) or not proof["run_id"] or
            not valid_digest(proof.get("policy_sha256")) or not isinstance(results, list) or not results):
        raise ValueError("invalid receipt run, policy digest or check list")
    names = set()
    for row in results:
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str) or not CHECK_NAME.fullmatch(name) or name.casefold() in names:
            raise ValueError("invalid or duplicate receipt check name")
        names.add(name.casefold())
        if not all(valid_digest(row.get(field)) for field in ("argv_sha256", "stdout_sha256", "stderr_sha256")):
            raise ValueError("invalid recorded digest")
        if "duration_ms" in row and (type(row["duration_ms"]) is not int or row["duration_ms"] < 0):
            raise ValueError("invalid check duration")
        code = row.get("exit_code")
        if "exit_code" not in row or (code is not None and type(code) is not int):
            raise ValueError("invalid check exit code")
    passed = all(row["exit_code"] == 0 for row in results)
    status = "passed" if passed else "failed"
    if proof.get("status") != status:
        raise ValueError("receipt status disagrees with observed exit codes")
    if receipt_head != head:
        raise StaleReceipt(receipt_head)
    checks = parse_policy(policy)
    if proof["policy_sha256"] != digest(policy) or len(checks) != len(results):
        raise ValueError("receipt differs from committed proof policy")
    for spec, row in zip(checks, results):
        if row["name"] != spec["name"] or row["argv_sha256"] != digest(canonical(spec["argv"])):
            raise ValueError("recorded checks differ from committed proof policy")
        if logs_dir is not None:
            for kind in ("stdout", "stderr"):
                if file_digest(logs_dir / (spec["name"] + "." + kind)) != row[kind + "_sha256"]:
                    raise ValueError("captured output differs from receipt")
    return status


def github_api_read(path, accept, limit):
    import http.client

    # HTTPSConnection only contacts this host and never follows redirects.
    connection = http.client.HTTPSConnection("api.github.com", timeout=15)
    headers = {"Accept": accept, "User-Agent": "flow-proof-verifier"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        if not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
            raise ValueError("Invalid GitHub token format.")
        headers["Authorization"] = f"Bearer {token}"
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"GitHub returned HTTP {response.status}. Check PR access, "
                             "the committed .flow/prove.json, and GH_TOKEN for private repositories.")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("GitHub response exceeds the verification size limit.")
        return data
    except (OSError, http.client.HTTPException):
        raise ValueError("Unable to read the GitHub pull request. Check network access and retry.") from None
    finally:
        connection.close()


def github_policy_blob(repo, head):
    # The Contents API follows symlinks. Walk Git objects so this reads
    # the same bytes as git show HEAD:.flow/prove.json, including a link blob.
    prefix = f"/repos/{repo}/git"
    media = "application/vnd.github+json"
    def object_id(value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
            raise ValueError("GitHub returned an invalid Git object ID for the proof policy.")
        return value

    try:
        commit = decode(github_api_read(f"{prefix}/commits/{head}", media, 1024 * 1024))
        sha = object_id(commit["tree"]["sha"])
        for name, kind in ((".flow", "tree"), ("prove.json", "blob")):
            tree = decode(github_api_read(f"{prefix}/trees/{sha}", media, 8 * 1024 * 1024))
            if tree["truncated"] is not False:
                raise ValueError("GitHub returned an incomplete tree for the committed proof policy.")
            entry = next((row for row in tree["tree"] if row["path"] == name), None)
            if entry is None or entry["type"] != kind:
                raise ValueError(f"The PR head needs a committed {POLICY} policy.")
            sha = object_id(entry["sha"])
    except (KeyError, TypeError, RecursionError, json.JSONDecodeError):
        raise ValueError("GitHub returned unexpected Git object metadata for the proof policy.") from None
    return github_api_read(f"{prefix}/blobs/{sha}", "application/vnd.github.raw+json", 256 * 1024)


def read_github_source(url, *, use_pr_body):
    """Read PR metadata and provide a policy reader bound to the same head."""
    from urllib.parse import urlsplit

    guidance = "Use a GitHub PR URL such as https://github.com/OWNER/REPO/pull/123."
    if not isinstance(url, str) or len(url) > 2048 or url != url.strip() or not url.isprintable():
        raise ValueError(guidance)
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ValueError(guidance) from None
    route = re.fullmatch(r"/([A-Za-z0-9_-]{1,100})/([A-Za-z0-9_.-]{1,100})/pull/([1-9][0-9]{0,17})/?",
                         parts.path)
    if (parts.scheme != "https" or parts.netloc.lower() != "github.com" or
            not route or route[2] in (".", "..")):
        raise ValueError(guidance)
    repo = f"{route[1]}/{route[2]}"
    number = int(route[3])

    def pull():
        data = github_api_read(f"/repos/{repo}/pulls/{number}", "application/vnd.github+json", 1024 * 1024)
        try:
            pr = decode(data)
            head, base = pr["head"]["sha"], pr["base"]
            body = "" if pr["body"] is None else pr["body"]
            if (type(pr["number"]) is not int or pr["number"] != number
                    or base["repo"]["full_name"].casefold() != repo.casefold()
                    or not re.fullmatch(r"[0-9a-f]{40}", head)
                    or not re.fullmatch(r"[0-9a-f]{40}", base["sha"])
                    or not isinstance(base["ref"], str) or not isinstance(body, str)):
                raise ValueError
            return head, base["sha"], base["ref"], body
        except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
            raise ValueError("GitHub returned unexpected pull request metadata.") from None

    metadata = pull()
    head, _, _, body = metadata
    # GitHub exposes fork PR commits in the base repository's PR references.
    # The PR's source branch, repo URL and download URLs never become HTTP targets.
    def read_policy():
        return github_policy_blob(repo, head)

    def revalidate():
        latest = pull()
        if latest[:3] != metadata[:3] or (use_pr_body and latest[3] != body):
            raise ValueError("The GitHub pull request changed during verification. Retry with its current state.")

    return head, read_policy, body, revalidate


def verify(repo, home, receipt, check_logs):
    key = proof_key(home, create=False)
    root, head = repo_head(repo)
    policy = git(root, "show", f"{head}:{POLICY}")
    status = verify_receipt(receipt.read_bytes(), key, head, policy,
                            logs_dir=receipt.parent if check_logs else None)
    return {"status": status, "head": head, "receipt": str(receipt)}, int(status != "passed")


def pr_body_verdict(home, head, read_policy, body):
    if isinstance(body, bytes):
        try:
            body = body.decode("utf-8")
        except UnicodeDecodeError:
            return {"status": "invalid", "head": head}
    if "<!-- flow-proof:" not in body:
        return {"status": "missing", "head": head}

    # Presence is observable without a key. Authenticating a submitted block
    # requires both the verifier's key and the policy at the inspected head.
    key = proof_key(home, create=False)
    policy = read_policy()
    parse_policy(policy)
    try:
        status = verify_receipt(extract_pr_receipt(body), key, head, policy)
    except StaleReceipt as exc:
        return {"status": "stale", "head": head, "receiptHead": exc.receipt_head}
    except (ValueError, RecursionError):
        status = "invalid"
    return {"status": status, "head": head}


def verify_pr_body(repo, home, stream=None):
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", repo):
        head, read_policy, body, revalidate = read_github_source(repo, use_pr_body=stream is None)
        verdict = pr_body_verdict(home, head, read_policy, body if stream is None else stream.read())
        revalidate()
        return verdict
    if stream is None:
        raise ValueError("a local checkout requires a receipt file or --pr-body with the proof Markdown on stdin; "
                         "use --repo https://github.com/OWNER/REPO/pull/123 to read a PR body")
    binary = trusted_git(repo)
    root, head = repo_head(repo, offline=True, binary=binary)
    def read_policy():
        return git(root, "show", f"{head}:{POLICY}", offline=True, binary=binary)

    return pr_body_verdict(home, head, read_policy, stream.read())


def doctor_key(home, root):
    try:
        check_home_location(home, root)
        if not home.exists():
            parent = next((p for p in home.parents if os.path.lexists(p)), None)
            if parent is None or not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
                return ({"status": "invalid", "fix": "Choose a FLOW_HOME with a writable, searchable parent directory."},
                        {"status": "unchecked"}, None)
        for directory in (home, home / "proofs"):
            if os.path.lexists(directory):
                entry = directory.lstat()
                if (not stat.S_ISDIR(entry.st_mode) or entry.st_mode & 0o077 or
                        entry.st_uid != os.geteuid() or not os.access(directory, os.W_OK | os.X_OK)):
                    raise ValueError("use private writable directories (0700)")
    except (OSError, ValueError):
        return ({"status": "unsafe", "fix": "Use private Flow directories outside Git and without symlinks."},
                {"status": "unchecked"}, None)
    path = home / "key"
    env_key = "FLOW_KEY" in os.environ
    existing = not env_key and os.path.lexists(path)
    if existing:
        entry = path.lstat()
        if (not stat.S_ISREG(entry.st_mode) or stat.S_IMODE(entry.st_mode) != 0o600
                or entry.st_uid != os.geteuid()):
            return {"status": "ready"}, {"status": "unsafe", "fix": "Use an owned regular key file with mode 0600."}, None
    try:
        if not env_key:
            private_dir(home)
        key = proof_key(home, create=not env_key)
        info = {"status": "ready", "source": "FLOW_KEY" if env_key else "install_key"}
        if not env_key and not existing:
            info["initialized"] = True
        return {"status": "ready"}, info, key
    except (OSError, ValueError):
        return {"status": "ready"}, {"status": "invalid", "fix": "Use a writable Flow home and a 32-byte key (base64 in FLOW_KEY, raw in the file)."}, None


def doctor_policy(root, head, read, key):
    def validate(data):
        if data is None:
            return "missing", None
        try:
            checks = parse_policy(data)
            for check in checks:
                if key is not None:
                    reject_signing_key(key, [check["name"], *check["argv"]])
            return "valid", checks
        except (ValueError, RecursionError):
            return "invalid", None

    path = root / POLICY
    if path.parent.is_symlink() or path.is_symlink() or (path.exists() and not path.is_file()):
        return {"status": "unsafe", "fix": "Use a regular .flow/prove.json inside the repository."}
    working = path.read_bytes() if path.is_file() else None
    entry = read("ls-tree", head, "--", POLICY) if head else b""
    committed = read("cat-file", "blob", f"{head}:{POLICY}") if entry else None
    working_status, working_checks = validate(working)
    committed_status, committed_checks = validate(committed)
    report = {"working": working_status, "committed": committed_status}
    if entry and not entry.startswith((b"100644 blob ", b"100755 blob ")):
        report["committed"] = "invalid"
    if report["working"] != "valid":
        return dict(report, status=report["working"], fix="Run Flow setup or restore a valid proof policy.")
    if working_checks != committed_checks or report["committed"] != "valid":
        return dict(report, status="pending_commit", fix="Commit .flow/prove.json before proving this configuration.")
    return dict(report, status="ready")


def doctor_skills(root):
    result = {"status": "optional", "install": "npx skills add pwngh/flow"}
    for host, folder in (("codex", ".agents"), ("claude", ".claude")):
        locations = [base / folder / "skills" for base in (root, Path.home()) if base is not None]
        availability = {}
        for name, script in (("flow-setup", "setup.py"), ("flow-prove", "flowd.py")):
            installed = any((loc / name / "SKILL.md").is_file() and (loc / name / "scripts" / script).is_file()
                            for loc in locations)
            availability[name] = "installed" if installed else "absent"
        result[host] = availability
    return result


def doctor(repo, home):
    """Report readiness; only a missing local signing key may be initialized."""
    root = head = None
    mode = os.environ.get("FLOW_CLI_ENTRYPOINT")
    checks = {
        "python": {"status": "ready", "version": sys.version.split()[0]},
        "runner": {"status": "ready", "entrypoint": mode if mode in ("native", "npx") else "python",
                   "engine": "stdlib Python proof runner"},
        "repository": {"status": "unchecked"}, "policy": {"status": "unchecked"},
    }
    if sys.version_info < (3, 10):
        checks["python"].update(status="invalid", fix="Install Python 3.10 or newer.")
    def read(*args):
        return git(root or repo, *args, offline=True, binary=binary)

    try:
        binary = trusted_git(repo)
    except FileNotFoundError as exc:
        checks["git"] = {"status": "missing", "fix": str(exc)}
    except ValueError as exc:
        checks["git"] = {"status": "unsafe", "fix": str(exc)}
    else:
        checks["git"] = {"status": "ready"}
        try:
            root = Path(os.fsdecode(read("rev-parse", "--show-toplevel")).rstrip("\n"))
            try:
                head = read("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
                state = {"status": "ready", "head": head}
            except ValueError:
                branch = read("symbolic-ref", "-q", "HEAD").decode().strip()
                if read("for-each-ref", "--format=%(refname)", branch):
                    raise ValueError("unreadable HEAD")
                state = {"status": "unborn", "fix": "Create the first commit."}
            # Suppress executable clean filters and FSMonitor hooks during status.
            options = ["-c", "core.fsmonitor=false"]
            for name in read("config", "-z", "--name-only", "--list").split(b"\0"):
                if name.startswith(b"filter.") and name.endswith((b".clean", b".process", b".required")):
                    options.extend(["-c", os.fsdecode(name) + ("=false" if name.endswith(b".required") else "=")])
            rows = read(*options, "status", "--porcelain=v1", "-z", "--no-renames",
                        "--ignore-submodules=dirty", "--untracked-files=all").split(b"\0")[:-1]
            untracked = sum(row.startswith(b"?? ") for row in rows)
            checks["repository"] = dict(state, clean=not rows, untracked_files=untracked,
                                        tracked_changes=len(rows) - untracked)
        except (OSError, ValueError):
            checks["repository"] = {"status": "invalid", "fix": "Use a readable Git working tree with a valid HEAD."}
    checks["skills"] = doctor_skills(root)
    try:
        checks["flow_home"], checks["signing_key"], key = doctor_key(home, root)
        if checks["repository"]["status"] in ("ready", "unborn"):
            checks["policy"] = doctor_policy(root, head, read, key)
    except (OSError, ValueError):
        checks["policy"] = {"status": "invalid", "fix": "Check permissions on FLOW_HOME and .flow/prove.json."}
    if any(c["status"] in {"missing", "unsafe", "invalid", "unchecked"} for c in checks.values()):
        return {"status": "error", "checks": checks}, 2
    if checks["policy"]["status"] == "pending_commit":
        return {"status": "pending_commit", "checks": checks}, 1
    return {"status": "ready", "checks": checks}, 0


def main():
    parser = argparse.ArgumentParser(prog="flowd", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("doctor", help="check local proof readiness and initialize a private signing key if needed")
    inspect.add_argument("--repo", type=Path, default=Path.cwd())
    run = commands.add_parser("prove", help="run committed verification checks and seal a receipt")
    run.add_argument("--repo", type=Path, default=Path.cwd())
    run.add_argument("--format", choices=("json", "markdown"), default="json",
                     help="emit JSON or a ready-to-paste PR body block")
    read = commands.add_parser("verify", help="verify a signed receipt for the current commit")
    source = read.add_mutually_exclusive_group()
    source.add_argument("receipt", type=Path, nargs="?")
    source.add_argument("--pr-body", action="store_true", help="read Markdown on stdin and report its receipt verdict")
    read.add_argument("--repo", default=".", help="checkout path or GitHub PR URL; a URL alone reads its live PR body")
    read.add_argument("--check-logs", action="store_true", help="also hash the adjacent private captures")
    args = parser.parse_args()
    home = Path(os.environ.get("FLOW_HOME") or Path.home() / ".flow").expanduser().absolute()
    os.umask(0o077)
    try:
        if args.command == "doctor":
            result, code = doctor(args.repo, home)
        elif args.command == "prove":
            result, code = prove(args.repo, home, markdown=args.format == "markdown")
        elif args.receipt is None:
            if args.check_logs:
                read.error("--check-logs requires a receipt file")
            result, code = verify_pr_body(args.repo, home, sys.stdin.buffer if args.pr_body else None), 0
        else:
            result, code = verify(Path(args.repo), home, args.receipt, args.check_logs)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"flowd {args.command}: {exc}", file=sys.stderr)
        return 2
    print(result if isinstance(result, str) else json.dumps(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
