"""Privacy before anything is written: redaction, private files, retention,
and no real data yet. All values are synthetic."""

import json
import logging
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

httpx2 = pytest.importorskip("httpx2")
pytest.importorskip("uvicorn")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from collector import short_socket_dir  # noqa: E402
from fake_anthropic import FakeAnthropic, serve  # noqa: E402
from sessions import KEY, Sim, body, sse, text, tool_result, tool_use, user  # noqa: E402
from test_recorder import RecorderThread, _sse_events, _wait_sealed  # noqa: E402

from flowd.gateway.server import Gateway  # noqa: E402
from flowd.session import read_session, retention, wire  # noqa: E402
from flowd.session.home import PrivacyError, check_private, load_config  # noqa: E402
from flowd.session.log import PayloadFilter  # noqa: E402
from flowd.session.redact import Redactor  # noqa: E402

# Synthetic secrets in credential shapes, and a value under a configured key.
PROMPT_SECRET = "sk-ant-api03-SYNTHETICpromptSECRET0000000000"
RESULT_SECRET = "ghp_SYNTHETICresultSECRET000000000000"
HEADER_SECRET = "sk-ant-api03-SYNTHETICheaderSECRET0000000000"
ANSWER_SECRET = "AKIASYNTHETIC0ANSWER"
SSN = "000-12-3456"
SECRETS = [PROMPT_SECRET, RESULT_SECRET, HEADER_SECRET, ANSWER_SECRET, SSN, "synthetic-token"]


def _run_session(home, caplog, redactor):
    call = tool_use("toolu_1", "lookup_employee", {"id": "E-17", "ssn": SSN})
    q = f"Look up E-17. My key is {PROMPT_SECRET}"
    upstream = FakeAnthropic([
        {"sse": _sse_events(sse([text("Checking."), call], "tool_use"))},
        {"sse": _sse_events(sse([text(f"Done. The record mentions {ANSWER_SECRET}.")]))},
    ])
    headers = {"x-claude-code-session-id": "priv-1", "authorization": "Bearer synthetic-token",
               "anthropic-beta": HEADER_SECRET, "x-claude-code-prompt-id": f"p-{HEADER_SECRET}"}
    first = body([user(q)])
    second = body([user(q), {"role": "assistant", "content": [text("Checking."), call]},
                   {"role": "user", "content": [tool_result("toolu_1", f"E-17 token {RESULT_SECRET}")]}])
    with caplog.at_level(logging.DEBUG):
        with RecorderThread(home, redactor=redactor), serve(upstream) as up:
            with serve(Gateway(up.url, KEY, wire.socket_path(home))) as gw, httpx2.Client() as client:
                for b in (first, second):
                    assert client.post(gw.url + "/v1/messages", json=b, headers=headers, timeout=10).status_code == 200
                # A malformed copy reaches the recorder too; it is logged, without its bytes.
                import socket
                with socket.socket(socket.AF_UNIX) as s:
                    s.connect(str(wire.socket_path(home)))
                    s.sendall(wire.encode({"type": "event", "session": PROMPT_SECRET}, PROMPT_SECRET.encode()))
            return _wait_sealed(home)


def test_redacted_value_reaches_no_file(caplog):
    home = short_socket_dir()
    (path,) = _run_session(home, caplog, Redactor(KEY, keys=["ssn"]))
    for f in home.rglob("*"):
        if f.is_file():
            data = f.read_bytes()
            for secret in SECRETS:
                assert secret.encode() not in data, (f, secret)
    for secret in SECRETS:
        assert secret not in caplog.text
    s = read_session(path, KEY)
    assert s.status == "sealed"
    request, answer = s.events[2], s.events[3]
    assert request["redacted"] == ["headers", "model_input", "tool_arguments", "tool_results"]
    assert answer["redacted"] == ["answer"]
    # Equal values stay equal: the prompt's secret is the same token in both requests.
    token = s.events[0]["content"]["body"]["json"]["messages"][0]["content"].split("My key is ")[1]
    assert token.startswith("[redacted:secret:") and token in json.dumps(request["content"])


def test_files_private(tmp_path):
    sim = Sim(tmp_path / "home")
    sim.call(body([user("Synthetic?")]))
    sim.seal()
    home = tmp_path / "home"
    for p in [home, *home.rglob("*")]:
        mode = stat.S_IMODE(p.stat().st_mode)
        assert mode == (0o700 if p.is_dir() else 0o600), (p, oct(mode))
    check_private(home)
    os.chmod(home, 0o755)
    with pytest.raises(PrivacyError):
        check_private(home)
    out = _flow(["recorder"], home)
    assert out.returncode == 2 and "others must not have access" in out.stderr
    # A private home holding one session file others can read.
    os.chmod(home, 0o700)
    (session,) = home.rglob("*.jsonl")
    os.chmod(session, 0o644)
    with pytest.raises(PrivacyError, match="jsonl"):
        check_private(home)


def test_retention(tmp_path):
    home = tmp_path / "home"
    old = home / "sessions" / "2026" / "10" / "01" / "a-000000000000.jsonl"
    new = home / "sessions" / "2026" / "12" / "01" / "b-000000000000.jsonl"
    for p in (old, new):
        p.parent.mkdir(parents=True)
        p.write_text("{}\n")
    now = time.time()
    os.utime(old, (now - 31 * 86400, now - 31 * 86400))
    assert retention.apply(home, 30, now=now) == 1
    assert not old.exists() and new.exists()
    os.utime(new, (now - 40 * 86400, now - 40 * 86400))
    os.chmod(home, 0o700)
    (home / "config.json").write_text('{"retention_days": 35}')
    os.chmod(home / "config.json", 0o600)
    out = _flow(["retention", "apply"], home)
    assert out.returncode == 0 and "removed 1 session file older than 35 days" in out.stdout
    assert not new.exists()
    # A sessions folder that is a link elsewhere is never walked.
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "x").mkdir(parents=True)
    (elsewhere / "x" / "keep.jsonl").write_text("{}")
    os.utime(elsewhere / "x" / "keep.jsonl", (0, 0))
    link_home = tmp_path / "linked"
    link_home.mkdir()
    (link_home / "sessions").symlink_to(elsewhere)
    with pytest.raises(ValueError):
        retention.apply(link_home, 30)
    assert (elsewhere / "x" / "keep.jsonl").exists()


def test_real_data_refused(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "config.json").write_text('{"data": "real"}')
    os.chmod(home / "config.json", 0o600)
    with pytest.raises(PrivacyError):
        load_config(home)
    out = _flow(["recorder"], home)
    assert out.returncode == 2 and "real data is refused" in out.stderr
    (home / "config.json").write_text("{}")
    assert load_config(home)["data"] == "synthetic"


def test_proxy_record_redacted():
    import subprocess as sp

    home = short_socket_dir()
    server = ("import sys, json\n"
              "for line in sys.stdin:\n"
              "    m = json.loads(line)\n"
              "    print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'content': [\n"
              f"        {{'type': 'text', 'text': 'token {RESULT_SECRET}'}}]}}}}), flush=True)\n")
    call = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "lookup", "arguments": {"ssn": SSN, "note": PROMPT_SECRET}}}) + "\n"
    with RecorderThread(home, redactor=Redactor(KEY, keys=["ssn"])):
        out = sp.run([sys.executable, "-m", "flowd.proxy.stdio", "--server", "hr", "--", sys.executable, "-c", server],
                     input=call.encode(), capture_output=True, env={**os.environ, "FLOW_HOME": str(home)}, timeout=20)
        assert out.returncode == 0, out.stderr
        deadline = time.monotonic() + 10
        while not any(b'"t":"end"' in p.read_bytes() for p in home.rglob("*.jsonl")):
            assert time.monotonic() < deadline
            time.sleep(0.02)
    (path,) = list((home / "proxy").rglob("*.jsonl"))
    data = path.read_bytes()
    assert b'"t":"call"' in data
    for secret in (SSN, PROMPT_SECRET, RESULT_SECRET):
        assert secret.encode() not in data


def test_redaction_rules():
    r = Redactor(KEY, keys=["content"], patterns=[r"E-17 token \S+"])
    content, changed = r.event("request", {"headers": [], "body": {"json": {"messages": [
        {"role": "user", "content": "plain prompt text"}]}}})
    assert "plain prompt text" not in json.dumps(content) and changed == ["model_input"]
    # A credential used as a JSON key is redacted too.
    content, changed = r.event("response", {"headers": [], "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": "x", "input": {PROMPT_SECRET: 1}}]}})
    assert PROMPT_SECRET not in json.dumps(content)
    # Overlapping matches: the earliest, longest one wins, replaced once.
    out = r.text(f"E-17 token {RESULT_SECRET}-tail")
    assert RESULT_SECRET not in out and out.startswith("[redacted:pattern:") and out.count("[redacted:") == 1
    # A partial overlap: the pattern ends inside the credential.
    partial = Redactor(KEY, patterns=[r"see ghp_SYN"])
    out = partial.text(f"see {RESULT_SECRET} now")
    assert "SECRET" not in out and out.endswith(" now") and out.count("[redacted:") == 1
    # A tool schema with a property named "type" is not a content block.
    content, _ = r.event("request", {"headers": [], "body": {"json": {"tools": [
        {"name": "t", "input_schema": {"properties": {"type": {"type": "string"}}}}]}}})
    assert content["body"]["json"]["tools"][0]["name"] == "t"
    # Data inside a tool's arguments never changes what part it is.
    _, changed = Redactor(KEY).event("response", {"headers": [], "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": "x", "input": {"type": "tool_result", "token": PROMPT_SECRET}}]}})
    assert changed == ["tool_arguments"]
    # Outside a message's content, a "type" value classifies nothing.
    _, changed = Redactor(KEY).event("request", {"headers": [], "body": {"json": {"tools": [
        {"name": "x", "input_schema": {"examples": [{"type": "tool_result", "token": PROMPT_SECRET}]}}]}}})
    assert changed == ["model_input"]
    # Inside a message's content, it does.
    _, changed = Redactor(KEY).event("request", {"headers": [], "body": {"json": {"messages": [{"role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "t", "content": PROMPT_SECRET}]}]}}})
    assert changed == ["tool_results"]
    # A message-shaped value inside tool arguments is still tool arguments.
    _, changed = Redactor(KEY).event("response", {"headers": [], "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": "x", "input": {"role": "user", "content": [
            {"type": "tool_result", "token": PROMPT_SECRET}]}}]}})
    assert changed == ["tool_arguments"]


def test_installed_log_filter_drops_a_short_payload(tmp_path):
    import io

    from flowd.session.log import Safe, Template, setup

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        setup()
        logging.getLogger("flowd.recorder").warning(Template("got %s (%s, %d)"), "hunter2", Safe("KeyError"), 7)
        # Synthetic payload text, preformatted into the message itself.
        logging.getLogger("some.library").warning("preformatted payload-one")
        logging.getLogger("flowd.x").warning("body=payload-two; retry=%d", 1)
    finally:
        root.removeHandler(handler)
    assert "hunter2" not in stream.getvalue() and "KeyError" in stream.getvalue() and "7" in stream.getvalue()
    assert "payload-one" not in stream.getvalue() and "payload-two" not in stream.getvalue()
    assert "from some.library was dropped" in stream.getvalue()


def test_log_filter_drops_payloads():
    from flowd.session.log import Template

    record = logging.LogRecord("flowd.recorder", logging.WARNING, __file__, 1,
                               Template("copy %s of %d bytes: %s"), (b"payload bytes", 13, "x" * 100), None)
    try:
        raise ValueError(PROMPT_SECRET)
    except ValueError:
        record.exc_info = sys.exc_info()
    PayloadFilter().filter(record)
    text_ = logging.Formatter().format(record)
    assert PROMPT_SECRET not in text_ and "payload bytes" not in text_ and "x" * 100 not in text_
    assert "13" in text_ and "ValueError" in text_


def _flow(args, home):
    return subprocess.run([sys.executable, "-c", "import sys; from flowd.cli import main; sys.exit(main())", *args],
                          capture_output=True, text=True, env={**os.environ, "FLOW_HOME": str(home)}, timeout=30)
