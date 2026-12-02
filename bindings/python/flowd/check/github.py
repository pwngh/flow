"""The release gate's two calls to GitHub, with the standard library only.

``read_candidate`` reads the pull request's ``flow/candidate.toml`` and the
one system prompt it names, at the exact head commit, through the contents
API, as data: nothing from the pull request is checked out, imported or run.
``post_check`` posts the ``flow/release-gate`` check run on that commit with
the GitHub App's installation token: success only for a passed verdict.

    python -m flowd.check.github read-candidate --repo O/R --sha SHA --out DIR
    python -m flowd.check.github post-check --repo O/R --sha SHA --report report.json [--markdown report.md]

The token comes from the environment (``GH_APP_TOKEN``), never an argument.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.github.com"
CHECK_NAME = "flow/release-gate"
CANDIDATE_FILE = "flow/candidate.toml"
MAX_PROMPT_BYTES = 200_000
_SHA = re.compile(r"[0-9a-f]{40}")
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_MODEL = re.compile(r"[A-Za-z0-9._:/@-]{1,100}")


class GateError(RuntimeError):
    """A plain reason; the check is posted as failed with it."""


def _request(method: str, url: str, token: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "flow-release-gate",
        **({"Content-Type": "application/json"} if data else {}),
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raise GateError(f"GitHub answered {exc.code} to {method} {urllib.parse.urlsplit(url).path}") from None


def _contents(api: str, repo: str, path: str, sha: str, token: str) -> bytes:
    url = f"{api}/repos/{repo}/contents/{urllib.parse.quote(path)}?ref={sha}"
    item = _request("GET", url, token)
    if not isinstance(item, dict) or item.get("type") != "file" or item.get("encoding") != "base64":
        raise GateError("a candidate file is missing at the head commit, or is not a file")
    return base64.b64decode(item["content"])


def _check_inputs(repo: str, sha: str) -> None:
    if not _REPO.fullmatch(repo):
        raise GateError("the repository must be owner/name")
    if not _SHA.fullmatch(sha):
        raise GateError("the head commit must be a full 40-character SHA")


def read_candidate(repo: str, sha: str, token: str, out: Path, *, api: str = API) -> dict:
    """Read the candidate at exactly ``sha`` as data. Returns {"model": ...}
    or {"system_prompt": <path of the saved prompt>}; writes nothing else."""
    _check_inputs(repo, sha)
    import tomllib  # Python 3.11 or newer; the gate's workflow sets up 3.12

    try:
        config = tomllib.loads(_contents(api, repo, CANDIDATE_FILE, sha, token).decode("utf-8"))
    except (UnicodeError, tomllib.TOMLDecodeError):
        raise GateError(f"{CANDIDATE_FILE} is not valid TOML") from None
    keys = set(config) & {"model", "system_prompt"}
    if len(keys) != 1 or set(config) - {"model", "system_prompt"}:
        raise GateError(f"{CANDIDATE_FILE} must set exactly one of model or system_prompt, and nothing else")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if "model" in config:
        model = config["model"]
        if not isinstance(model, str) or not _MODEL.fullmatch(model):
            raise GateError("model must be a plain model id")
        return {"model": model}
    path = config["system_prompt"]
    if (not isinstance(path, str) or not path or path.startswith("/") or "\\" in path
            or any(part in ("", ".", "..") for part in path.split("/"))):
        raise GateError("system_prompt must be a relative path inside the repository")
    prompt = _contents(api, repo, path, sha, token)
    if len(prompt) > MAX_PROMPT_BYTES:
        raise GateError(f"the system prompt is over {MAX_PROMPT_BYTES} bytes")
    try:
        prompt.decode("utf-8")
    except UnicodeError:
        raise GateError("the system prompt is not UTF-8 text") from None
    saved = out / "candidate-system-prompt.txt"
    saved.write_bytes(prompt)
    return {"system_prompt": str(saved)}


def post_check(repo: str, sha: str, token: str, report: dict | None, markdown: str = "", *,
               reason: str | None = None, api: str = API) -> dict:
    """Post ``flow/release-gate`` on ``sha``. ``report`` is flow check's JSON;
    without one (the gate could not run), the check fails with ``reason``."""
    _check_inputs(repo, sha)
    verdict = (report or {}).get("verdict", "inconclusive")
    if report is None:
        title, summary = "The release gate could not run", f"Reason: `{reason or 'unknown'}`."
    else:
        title = f"Release check {verdict} ({report.get('reason')})"
        summary = markdown[:60_000] or f"Verdict: {verdict}."
    return _request("POST", f"{api}/repos/{repo}/check-runs", token, {
        "name": CHECK_NAME,
        "head_sha": sha,
        "status": "completed",
        "conclusion": "success" if report is not None and verdict == "passed" else "failure",
        "output": {"title": title[:255], "summary": summary},
    })


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m flowd.check.github")
    sub = parser.add_subparsers(dest="cmd", required=True)
    rc = sub.add_parser("read-candidate")
    rc.add_argument("--repo", required=True)
    rc.add_argument("--sha", required=True)
    rc.add_argument("--out", required=True)
    pc = sub.add_parser("post-check")
    pc.add_argument("--repo", required=True)
    pc.add_argument("--sha", required=True)
    pc.add_argument("--report", help="flow check's JSON report; missing means the gate could not run")
    pc.add_argument("--markdown")
    pc.add_argument("--reason", default="the release gate did not produce a report")
    args = parser.parse_args(argv)
    token = os.environ.get("GH_APP_TOKEN", "")
    if not token:
        print("GH_APP_TOKEN is not set", file=sys.stderr)
        return 2
    try:
        if args.cmd == "read-candidate":
            found = read_candidate(args.repo, args.sha, token, Path(args.out))
            print(json.dumps(found))
            return 0
        report = None
        if args.report and Path(args.report).is_file():
            report = json.loads(Path(args.report).read_text())
        markdown = Path(args.markdown).read_text() if args.markdown and Path(args.markdown).is_file() else ""
        post_check(args.repo, args.sha, token, report, markdown, reason=args.reason)
        return 0
    except GateError as exc:
        print(f"release gate: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
