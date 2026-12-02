"""``flow view``: local only, token required, every value escaped. Synthetic data."""

import http.client
import os
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from sessions import KEY, Sim, body, sse, text, tool_result, tool_use, user  # noqa: E402

from flowd.viewer.server import serve  # noqa: E402

EVIL = "<script>alert('synthetic')</script>"


@pytest.fixture
def view(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "key").write_bytes(KEY)
    os.chmod(home / "key", 0o600)
    sim = Sim(home)
    call = tool_use("toolu_1", "hr_lookup_employee", {"id": "E-17", "note": EVIL})
    sim.call(body([user(f"Is E-17 on leave? {EVIL}")]), sse([text("Checking."), call], "tool_use"))
    sim.call(body([user(f"Is E-17 on leave? {EVIL}"), {"role": "assistant", "content": [text("Checking."), call]},
                   {"role": "user", "content": [tool_result("toolu_1", f"on leave {EVIL}")]}]),
             sse([text("Yes, until May.")]))
    # A side request: a short background-like call that starts no chain.
    sim.call(body([{"role": "assistant", "content": "x"}, user(f"Title? {EVIL}")], model="claude-haiku-4-5"),
             sse([text("Leave check")]))
    sim.seal()
    server = serve(home)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server, sim.path().relative_to(home / "sessions")
    server.shutdown()
    server.server_close()


def _get(server, path, headers=None, token=True):
    port = server.server_address[1]
    if token:
        path += ("&" if "?" in path else "?") + f"t={server.viewer.token}"
    h = {"Host": f"127.0.0.1:{port}"}
    h.update(headers or {})
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path, headers=h)
    r = conn.getresponse()
    return r.status, dict(r.getheaders()), r.read().decode()


def test_pages_show_the_session_escaped(view):
    server, rel = view
    status, headers, page = _get(server, "/")
    assert status == 200 and str(rel) in page and "sealed" in page
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    status, _, page = _get(server, f"/session?file={rel}")
    assert status == 200
    assert "Chain at event 1" in page and "eligible" in page and "hr_lookup_employee" in page
    assert "on leave" in page and "Yes, until May." in page
    assert EVIL not in page and "&lt;script&gt;" in page
    assert "Side requests" in page and "Leave check" in page and "claude-haiku-4-5" in page


def test_token_host_and_origin_required(view):
    server, rel = view
    assert _get(server, "/", token=False)[0] == 403
    assert _get(server, "/?t=wrong", token=False)[0] == 403
    status, headers, page = _get(server, "/")
    assert status == 200 and "Set-Cookie" not in headers
    # Every link on the page carries the token.
    assert f"t={server.viewer.token}" in page
    assert _get(server, "/", {"Host": "evil.example:80"})[0] == 403
    assert _get(server, "/", {"Origin": "https://evil.example"})[0] == 403


def test_only_indexed_files_are_served(view):
    server, rel = view
    assert _get(server, "/session?file=../../key")[0] == 404
    assert _get(server, "/session?file=" + "/etc/passwd")[0] == 404


def test_a_home_that_is_not_private_is_reported(view):
    server, rel = view
    os.chmod(server.viewer.home, 0o755)
    status, _, page = _get(server, "/")
    assert status == 503 and "others must not have access" in page


def test_tool_calls_show_their_label_when_labels_exist(view):
    pytest.importorskip("flowd.session.labels")
    server, rel = view
    _, _, page = _get(server, f"/session?file={rel}")

    assert "hr_lookup_employee</b> <span class=muted>toolu_1 · read (name)" in page


def _table(**models):
    import json

    from flowd.money import PriceTable

    return PriceTable.from_bytes(json.dumps({"version": "synthetic-7", "currency": "USD", "per_tokens": 1000,
                                             "models": models}).encode())


def test_cost_estimated_with_its_table(view):
    server, rel = view
    table = _table(**{"claude-sonnet-4-5": {"input_tokens": 300, "output_tokens": 1500,
                                            "cache_read_input_tokens": 30}})
    server.viewer.prices = table
    _, _, page = _get(server, f"/session?file={rel}")
    # Each answer: 40 input and 17 output tokens. The chain has two answers: 75,000 / 1,000.
    assert "Chain: cost estimated 0.75 USD" in page
    # The session adds the side request: 112,500 / 1,000 = 112.5, half to even: 112.
    assert "Session: cost estimated 1.12 USD" in page
    assert f"price table synthetic-7, sha256 {table.sha256}" in page


def test_cost_unknown_never_zero(view):
    server, rel = view
    _, _, page = _get(server, f"/session?file={rel}")
    assert "Session: <span class=muted>cost unknown: no price table" in page
    assert "Chain: <span class=muted>cost unknown: no price table" in page
    server.viewer.prices = _table(**{"claude-sonnet-4-5": {"input_tokens": 300}})  # no output price
    _, _, page = _get(server, f"/session?file={rel}")
    assert "cost unknown: no price for output_tokens on claude-sonnet-4-5" in page
    assert "estimated" not in page and "0.00 USD" not in page


def test_flow_view_refuses_a_bad_price_table(tmp_path, capsys, monkeypatch):
    from flowd.viewer.server import run

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("FLOW_HOME", str(home))
    bad = tmp_path / "prices.json"
    bad.write_text('{"version": "x", "currency": "USD", "per_tokens": 0, "models": {}}')
    old = os.umask(0o022)
    try:
        assert run(prices=str(bad)) == 2
    finally:
        os.umask(old)
    assert "cannot read the price table" in capsys.readouterr().err


def test_an_answer_without_a_model_name_is_unknown():
    from flowd.viewer.server import _calls

    responses = [{"content": {"status": 200, "message": {"model": ["x"], "usage": {"input_tokens": 3}}}},
                 {"content": {"status": 529, "message": None}}]
    assert _calls(responses) == [("", None)]
