"""flow-session(5): canonical JSON, the writer, and the reader's seal check."""

import decimal
import json
import os
import stat
import struct
from datetime import datetime, timezone

import pytest

from flowd.session import SessionWriter, read_session, session_path
from flowd.session import chain
from flowd.session.jcs import CanonicalError, canonical

KEY = bytes(range(32))

HEADER = {
    "agent": {"name": "claude-code", "session_id": "s-1"},
    "api": "anthropic-messages",
    "upstream": "https://api.anthropic.com",
    "data": "synthetic",
    "redaction": {"policy": "default", "version": 1},
    "chain_rule_version": 1,
    "recorder_version": "0.1.0",
    "started_at": "2026-12-02T00:00:00Z",
}


def _events(count):
    """What the gateway and recorder would produce for ``count`` events."""
    c = chain.Chain(KEY)
    out = []
    for i in range(count):
        e = chain.event_hash(KEY, f"raw event {i}".encode())
        n, h = c.add(e)
        out.append({
            "n": n,
            "event_hmac": e.hex(),
            "chain_hmac": h.hex(),
            "kind": "request" if i % 2 == 0 else "response",
            "prompt_id": "p-1",
            "request_class": "main",
            "agent_id": None,
            "content": {"body": {"messages": [{"role": "user", "content": f"synthetic {i}"}]}},
            "redacted": [],
        })
    return out, c


def _write(tmp_path, events, *, seal=None, name="s.jsonl"):
    path = tmp_path / name
    w = SessionWriter(path, HEADER)
    for ev in events:
        w.event(ev)
    if seal is not None:
        w.seal(*seal)
    else:
        w.close()
    return path


def test_round_trip(tmp_path):
    events, c = _events(4)
    path = _write(tmp_path, events, seal=(c.count, c.last.hex()))
    s = read_session(path, KEY)
    assert s.status == "sealed", s.reasons
    assert s.header["format"] == "flow-session" and s.header["version"] == 1
    assert s.header["agent"] == HEADER["agent"]
    assert [ev["content"] for ev in s.events] == [ev["content"] for ev in events]
    assert [ev["n"] for ev in s.events] == [1, 2, 3, 4]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # Every line is canonical JSON.
    for line in path.read_bytes().splitlines():
        assert canonical(json.loads(line)) == line


def test_records_reach_the_os_before_the_seal(tmp_path):
    events, _ = _events(2)
    path = tmp_path / "open.jsonl"
    w = SessionWriter(path, HEADER)
    w.event(events[0])
    w.event(events[1])
    # Still open and idle: another reader already sees both events.
    assert len(read_session(path, KEY).events) == 2
    w.close()


class _ShortWrites:
    """A file whose writes take at most 7 bytes; at the end of its budget it
    fails like a full disk, or returns 0."""

    def __init__(self, f, budget, at_end):
        self._f, self._budget, self._at_end = f, budget, at_end

    def write(self, data):
        if self._budget == 0:
            if self._at_end == "error":
                raise OSError(28, "No space left on device")
            return 0
        n = self._f.write(bytes(data[:min(7, self._budget)]))
        self._budget -= n
        return n

    def __getattr__(self, name):
        return getattr(self._f, name)


@pytest.mark.parametrize("at_end", ["error", "zero"])
def test_short_and_failed_writes(tmp_path, at_end):
    events, _ = _events(2)
    path = tmp_path / "full.jsonl"
    w = SessionWriter(path, HEADER)
    first = len(path.read_bytes())
    w._file = _ShortWrites(w._file, 10**6, at_end)
    w.event(events[0])  # many short writes, one whole line
    w._file._budget = 20  # the next record is cut off
    with pytest.raises(OSError):
        w.event(events[1])
    with pytest.raises(ValueError):
        w.event(events[1])  # closed: nothing lands after the torn line
    s = read_session(path, KEY)
    assert len(path.read_bytes()) > first
    assert s.status == "incomplete" and len(s.events) == 1


def test_seal_valid(tmp_path):
    events, c = _events(3)
    good = read_session(_write(tmp_path, events, seal=(3, c.last.hex()), name="a"), KEY)
    assert good.status == "sealed" and good.reasons == []
    # The same file read with another key does not chain.
    assert read_session(tmp_path / "a", bytes(32)).status == "invalid"
    wrong = read_session(_write(tmp_path, events, seal=(3, "00" * 32), name="b"), KEY)
    assert wrong.status == "invalid"


@pytest.mark.parametrize("lost", [1, 4], ids=["interior", "final"])
def test_lost_event_breaks_seal(tmp_path, lost):
    events, c = _events(5)
    kept = [ev for ev in events if ev["n"] != lost + 1]
    s = read_session(_write(tmp_path, kept, seal=(c.count, c.last.hex())), KEY)
    assert s.status == "invalid", s.reasons


def test_gap_record_disqualifies(tmp_path):
    events, c = _events(2)
    path = tmp_path / "g"
    w = SessionWriter(path, HEADER)
    w.event(events[0])
    w.gap({"reason": "queue full", "lost": 1})
    w.event(events[1])
    w.seal(c.count, c.last.hex())
    s = read_session(path, KEY)
    assert s.status == "invalid"
    assert any("lost" in r for r in s.reasons)


def test_changed_content_detected(tmp_path):
    events, c = _events(2)
    path = _write(tmp_path, events, seal=(c.count, c.last.hex()))
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"synthetic 1", b"synthetic X"))
    assert read_session(path, KEY).status == "invalid"
    path.write_bytes(raw.replace(b"synthetic 1", b"\\ud800"))  # no canonical form
    assert read_session(path, KEY).status == "invalid"
    path.write_bytes(raw.replace(b'"n":2', b'"n":2.0'))
    assert read_session(path, KEY).status == "invalid"
    path.write_bytes(raw.replace(b'"synthetic 1"', b"1" + b"0" * 400))  # past a double
    assert read_session(path, KEY).status == "invalid"


def test_missing_seal_incomplete(tmp_path):
    events, _ = _events(3)
    path = _write(tmp_path, events)
    s = read_session(path, KEY)
    assert s.status == "incomplete"
    assert len(s.events) == 3
    # A crash mid-line leaves a torn last line: still incomplete, never misread.
    with open(path, "ab") as f:
        f.write(b'{"t":"event","n":4,"ev')
    s = read_session(path, KEY)
    assert s.status == "incomplete" and len(s.events) == 3
    # A crash before the header's newline: incomplete too.
    for torn in (b"", b'{"t":"header","for'):
        path.write_bytes(torn)
        assert read_session(path, KEY).status == "incomplete"


def test_folders_private_whatever_the_umask(tmp_path):
    old = os.umask(0o022)
    try:
        path = session_path(tmp_path / "home", "s")
        SessionWriter(path, HEADER).close()
    finally:
        os.umask(old)
    folder = path.parent
    while folder != tmp_path:
        assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700, folder
        folder = folder.parent


def test_session_path_is_safe(tmp_path):
    when = datetime(2026, 12, 2, tzinfo=timezone.utc)
    p = session_path(tmp_path, "abc-123", when)
    assert p.parent == tmp_path / "sessions" / "2026" / "12" / "02"
    assert p.name.startswith("abc-123-") and p.suffix == ".jsonl"
    for hostile in ("../../etc/passwd", "..", "a/b", "x" * 65, ""):
        q = session_path(tmp_path, hostile, when)
        assert q.parent == p.parent and "/" not in q.name and not q.name.startswith(".")


# RFC 8785 section 3.2.2 and 3.2.3, and the number table in appendix B.
_RFC_INPUT = (
    '{"numbers": [333333333.33333329, 1E30, 4.50, 2e-3, 0.000000000000000000000000001],'
    ' "string": "\\u20ac$\\u000F\\u000aA\'\\u0042\\u0022\\u005c\\\\\\"\\/",'
    ' "literals": [null, true, false]}'
)
_RFC_OUTPUT = (
    '{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],'
    '"string":"€$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}'
)
_SORT_INPUT = (
    '{"\\u20ac": "Euro Sign", "\\r": "Carriage Return", "\\ufb33": "Hebrew Letter Dalet With Dagesh",'
    ' "1": "One", "\\ud83d\\ude00": "Emoji: Grinning Face", "\\u0080": "Control",'
    ' "\\u00f6": "Latin Small Letter O With Diaeresis"}'
)
_SORT_KEYS = ["\r", "1", "\u0080", "ö", "€", "\U0001f600", "דּ"]
_NUMBERS = {
    "0000000000000000": "0",
    "8000000000000000": "0",
    "0000000000000001": "5e-324",
    "8000000000000001": "-5e-324",
    "7fefffffffffffff": "1.7976931348623157e+308",
    "ffefffffffffffff": "-1.7976931348623157e+308",
    "4340000000000000": "9007199254740992",
    "c340000000000000": "-9007199254740992",
    "4430000000000000": "295147905179352830000",
    "44b52d02c7e14af5": "9.999999999999997e+22",
    "44b52d02c7e14af6": "1e+23",
    "44b52d02c7e14af7": "1.0000000000000001e+23",
    "444b1ae4d6e2ef4e": "999999999999999700000",
    "444b1ae4d6e2ef4f": "999999999999999900000",
    "444b1ae4d6e2ef50": "1e+21",
    "3eb0c6f7a0b5ed8c": "9.999999999999997e-7",
    "3eb0c6f7a0b5ed8d": "0.000001",
    "41b3de4355555553": "333333333.3333332",
    "41b3de4355555554": "333333333.33333325",
    "41b3de4355555555": "333333333.3333333",
    "41b3de4355555556": "333333333.3333334",
    "41b3de4355555557": "333333333.33333343",
    "becbf647612f3696": "-0.0000033333333333333333",
    "43143ff3c1cb0959": "1424953923781206.2",
}


def test_jcs_rfc8785_vectors():
    assert canonical(json.loads(_RFC_INPUT)) == _RFC_OUTPUT.encode("utf-8")
    sorted_ = json.loads(canonical(json.loads(_SORT_INPUT)))
    assert list(sorted_) == _SORT_KEYS
    for bits, text in _NUMBERS.items():
        value = struct.unpack(">d", bytes.fromhex(bits))[0]
        assert canonical(value) == text.encode(), bits
    # An integer past 2**53 is a double in JSON, as in the table above.
    assert canonical(295147905179352825856) == b"295147905179352830000"
    for bits in ("7fffffffffffffff", "7ff0000000000000"):
        with pytest.raises(CanonicalError):
            canonical(struct.unpack(">d", bytes.fromhex(bits))[0])
    with pytest.raises(CanonicalError):
        canonical(json.loads('"\\ud800"'))
    # The caller's decimal context does not change the digits.
    with decimal.localcontext(decimal.Context(prec=3)):
        assert canonical(1.2345) == b"1.2345"
