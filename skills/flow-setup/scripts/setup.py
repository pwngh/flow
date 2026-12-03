#!/usr/bin/env python3
"""Apply confirmed proof settings and install the bundled Python runner."""

import argparse
import json
import os
import runpy
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

START = "<!-- flow:proof-rules:start -->"
END = "<!-- flow:proof-rules:end -->"
CLI_MARKER = b"# Installed by Flow's flow-setup skill.\n"


def replace_file(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            os.fchmod(tmp.fileno(), mode)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def install_runner(source):
    runner = source.read_bytes()
    shebang, _, body = runner.partition(b"\n")
    if shebang != b"#!/usr/bin/env python3" or not body:
        raise ValueError("expected the bundled flow-prove/scripts/flowd.py")
    data = b"#!/usr/bin/env -S python3 -I -S\n" + CLI_MARKER + body
    home = Path(os.environ.get("FLOW_HOME") or Path.home() / ".flow").expanduser().absolute()
    for directory in (home, home / "bin"):
        if directory.is_symlink():
            raise ValueError(f"refusing to install through symlink {directory}")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.stat().st_mode & 0o077:
            raise ValueError(f"{directory} must be private (0700)")
    for name in ("flowd", "flowd-proof"):
        path = home / "bin" / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            continue
        if path.exists():
            with path.open("rb") as existing:
                existing.readline(128)
                if existing.readline(128) != CLI_MARKER:
                    continue
                existing.seek(0)
                if existing.read() == data and os.access(path, os.X_OK):
                    return path
        replace_file(path, data, 0o700)
        return path
    # Both names belong to the user. The skill can still use its own runner.
    return source.resolve()


def rules_text(text, merge_bar, reviewers):
    if text.count(START) != text.count(END) or text.count(START) > 1:
        raise ValueError("ambiguous Flow rule markers; preserve the file and resolve the markers")
    newline = "\r\n" if "\r\n" in text else "\n"
    merge_rule = (
        "Hold the PR for a passing receipt on the current head before merge."
        if merge_bar == "required" else
        "Report missing or failed proof to the reviewer. The proof policy is advisory."
    )
    block = newline.join([
        START, "## Flow proof", "",
        "Use the flow-prove skill or `flowd prove` to run the committed checks in "
        "`.flow/prove.json`. Paste the complete Markdown proof block into the PR description.",
        merge_rule, f"Reviewers: {reviewers}", END,
    ])
    if START in text:
        begin = text.index(START)
        end = text.index(END)
        if end < begin:
            raise ValueError("Flow rule markers are reversed")
        return text[:begin] + block + text[end + len(END):]
    gap = "" if not text or text.endswith(newline * 2) else (
        newline if text.endswith(newline) else newline * 2
    )
    return text + gap + block + newline


def configure(args, policy, parse_policy):
    reviewers = args.reviewers.strip()
    if not reviewers or len(reviewers.splitlines()) != 1 or START in reviewers or END in reviewers:
        raise ValueError("reviewers must be one line (use 'none' when applicable)")
    result = subprocess.run(
        ["git", "-C", str(args.repo), "rev-parse", "--show-toplevel"],
        check=True, stdout=subprocess.PIPE, text=True,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    )
    root = Path(result.stdout.rstrip("\n")).resolve()
    home = Path(os.environ.get("FLOW_HOME") or Path.home() / ".flow").expanduser().resolve()
    if home.is_relative_to(root):
        raise ValueError("set FLOW_HOME to a private directory outside the source repository")
    policy_path = root / ".flow" / "prove.json"
    if policy_path.is_symlink() or policy_path.parent.is_symlink():
        raise ValueError("expected .flow/prove.json inside the repository")
    changes = {}
    try:
        previous = parse_policy(policy_path.read_bytes())
    except (FileNotFoundError, ValueError):
        previous = None
    if previous != policy["checks"]:
        changes[policy_path] = (json.dumps(policy, indent=2, ensure_ascii=False) + "\n").encode()

    rules = [root / "AGENTS.md", root / "CLAUDE.md"]
    for path in rules:
        # A shared CLAUDE.md -> AGENTS.md is common. Preserve that link.
        target = path.resolve()
        if target not in rules:
            raise ValueError(f"{path.name} links to {target}; preserve it and configure manually")
        before = target.read_bytes() if target.exists() else b""
        after = rules_text(before.decode(), args.merge_bar, reviewers).encode()
        if after != before:
            changes[target] = after

    runner = install_runner(args.runner)
    policy_path.parent.mkdir(exist_ok=True)
    for path, data in changes.items():
        mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
        replace_file(path, data, mode)
    return {"runner": str(runner), "changed": [str(path.relative_to(root)) for path in changes]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--merge-bar", choices=("required", "advisory"), required=True)
    parser.add_argument("--reviewers", required=True)
    args = parser.parse_args()
    try:
        # The installed companion owns the policy schema and duplicate-field rules.
        # Loading its functions also keeps the two independently installed skills aligned.
        engine = runpy.run_path(str(args.runner))
        policy = {"checks": engine["parse_policy"](sys.stdin.buffer.read())}
        home = Path(os.environ.get("FLOW_HOME") or Path.home() / ".flow").expanduser()
        if "FLOW_KEY" in os.environ or (home / "key").exists():
            key = engine["proof_key"](home, create=False)
            fields = [args.reviewers]
            for check in policy["checks"]:
                fields.extend([check["name"], *check["argv"]])
            engine["reject_signing_key"](key, fields)
        print(json.dumps(configure(args, policy, engine["parse_policy"])))
    except (KeyError, OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"Flow setup: {exc}\n")


if __name__ == "__main__":
    main()
