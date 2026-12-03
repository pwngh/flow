"""Verify a proof on a live pull request using only trusted code and GitHub data."""

from __future__ import annotations

import argparse
import base64
import runpy
import os
import sys
from pathlib import Path
from types import SimpleNamespace

from . import github

CHECK_NAME = "flow/prove"


def _skill_runner():
    # The composite action ships the skill in the same pinned checkout. Use its
    # exact validation and marker formats without adding the checkout to sys.path.
    script = Path(__file__).resolve().parents[4] / "skills/flow-prove/scripts/flowd.py"
    return SimpleNamespace(**runpy.run_path(str(script)))


def _live_pull(api, repo, number, head, base_ref, token):
    metadata = github._request("GET", f"{api}/repos/{repo}", token)
    pull = github._request("GET", f"{api}/repos/{repo}/pulls/{number}", token)
    if (metadata["full_name"].casefold() != repo.casefold() or
            metadata["default_branch"] != base_ref or
            pull["base"]["repo"]["full_name"].casefold() != repo.casefold() or
            pull["number"] != number or pull["state"] != "open" or
            pull["base"]["ref"] != base_ref):
        raise github.GateError("The pull request must be open against this repository's default branch.")
    if pull["head"]["sha"] != head:
        raise github.GateError("The pull request head changed. A check for its current commit is required.")
    base_sha = pull["base"]["sha"]
    github._check_inputs(repo, base_sha)
    # Head commits of fork PRs can be read through the base repo's PR refs.
    # Neither a URL nor a repository name from PR-controlled text is followed.
    return base_sha, pull["body"] or ""


def _verify(api, repo, number, head, base_ref, token):
    base_sha, body = _live_pull(api, repo, number, head, base_ref, token)
    runner = _skill_runner()
    try:
        receipt = runner.extract_pr_receipt(body)
    except (ValueError, RecursionError) as exc:
        raise github.GateError("Supply exactly one valid Flow proof block in the pull request body.") from exc
    base_policy = github._contents(api, repo, runner.POLICY, base_sha, token)
    head_policy = github._contents(api, repo, runner.POLICY, head, token)
    if head_policy != base_policy:
        raise github.GateError("The committed proof policy differs from the default branch policy.")
    try:
        key = base64.b64decode(os.environ.get("FLOW_KEY", ""), validate=True)
        if len(key) != 32:
            raise ValueError
    except ValueError as exc:
        raise github.GateError("The protected FLOW_KEY must encode a 32-byte key.") from exc
    try:
        status = runner.verify_receipt(receipt, key, head, base_policy)
    except (ValueError, RecursionError) as exc:
        raise github.GateError("Receipt authentication or validation against the required checks failed.") from exc
    if status != "passed":
        raise github.GateError("The receipt records a failed verification check.")
    if _live_pull(api, repo, number, head, base_ref, token) != (base_sha, body):
        raise github.GateError("The base commit or pull request body changed during verification.")


def check_receipt(repo, number, head, base_ref, token, *, api=github.API):
    """Create a pending App check on the event SHA, then complete that check."""
    github._check_inputs(repo, head)
    if number < 1 or not base_ref:
        raise github.GateError("A pull request number and its default base branch are required.")
    url = f"{api}/repos/{repo}/check-runs"
    check = github._request("POST", url, token, {
        "name": CHECK_NAME, "head_sha": head, "status": "in_progress",
    })
    check_id = check.get("id")
    if type(check_id) is not int or check_id <= 0:
        raise github.GateError("GitHub did not return a check run ID.")
    try:
        _verify(api, repo, number, head, base_ref, token)
    except github.GateError as exc:
        conclusion, summary = "failure", str(exc)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, RecursionError):
        conclusion, summary = "failure", "Unable to read or validate the required proof data."
    else:
        conclusion, summary = "success", "The signed receipt records a pass for every required check at the exact pull request head."
    github._request("PATCH", f"{url}/{check_id}", token, {
        "status": "completed", "conclusion": conclusion,
        "output": {"title": "Flow proof passed" if conclusion == "success" else "Flow proof failed", "summary": summary},
    })
    print(summary)
    return conclusion == "success"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--head", required=True)
    parser.add_argument("--base-ref", required=True)
    args = parser.parse_args(argv)
    token = os.environ.get("GH_APP_TOKEN")
    if not token:
        print("GH_APP_TOKEN is required to publish the proof check.", file=sys.stderr)
        return 2
    try:
        return 0 if check_receipt(args.repo, args.pr, args.head, args.base_ref, token) else 1
    except (github.GateError, OSError, ValueError):
        print("Unable to publish the Flow proof check on GitHub.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
