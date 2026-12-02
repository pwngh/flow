"""Read one session file and check its seal (``flow-session(5)``).

``read_session`` returns the records and a status:

- ``sealed``: the file ends with a seal, every event from 1 to ``count`` is
  present in order, the hashes chain to ``last_hash``, and nothing was lost.
- ``incomplete``: no seal yet (the session is open, or the gateway died). A
  final line cut off mid-write is dropped.
- ``invalid``: something was lost or damaged: a missing or repeated event, a
  gap record, a hash that does not chain, a stored record that changed, or a
  seal that does not match. An invalid session is disqualified for good.

``reasons`` says why, in plain words.
"""

from __future__ import annotations

import hmac
import json
from dataclasses import dataclass, field
from pathlib import Path

from . import chain
from .jcs import CanonicalError
from .writer import FORMAT, VERSION, content_sha256

__all__ = ["Session", "UnsupportedSession", "read_session"]


class UnsupportedSession(ValueError):
    """Not a session file, or a format version this reader does not know."""


@dataclass
class Session:
    path: Path
    header: dict
    events: list[dict] = field(default_factory=list)
    gaps: list[dict] = field(default_factory=list)
    seal: dict | None = None
    status: str = "incomplete"
    reasons: list[str] = field(default_factory=list)


def _hex32(value) -> bytes | None:
    if not isinstance(value, str) or len(value) != 64:
        return None
    try:
        return bytes.fromhex(value)
    except ValueError:
        return None


_EVENT_FIELDS = (
    "n", "event_hmac", "chain_hmac", "kind", "prompt_id", "request_class",
    "agent_id", "content", "redacted", "content_sha256",
)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _content_ok(ev: dict) -> bool:
    try:
        return ev["content_sha256"] == content_sha256(ev["content"])
    except CanonicalError:
        return False


def read_session(path, key: bytes) -> Session:
    path = Path(path)
    data = path.read_bytes()
    lines = data.split(b"\n")
    # A file always ends with a newline, so the last piece is empty. If it is
    # not, the writer stopped mid-line.
    torn = lines.pop() != b""
    if not lines:
        # Nothing whole was written yet, not even the header.
        return Session(path=path, header={}, reasons=["no complete header: the writer stopped at once"])

    try:
        header = json.loads(lines[0])
    except ValueError:
        header = None
    if not isinstance(header, dict) or header.get("t") != "header" or header.get("format") != FORMAT:
        raise UnsupportedSession(f"{path} is not a {FORMAT} file")
    if header.get("version") != VERSION:
        raise UnsupportedSession(f"{path} is {FORMAT} version {header.get('version')!r}; this reader reads {VERSION}")

    session = Session(path=path, header=header)
    bad = session.reasons

    for number, raw in enumerate(lines[1:], start=2):
        try:
            record = json.loads(raw)
        except ValueError:
            record = None
        if not isinstance(record, dict):
            bad.append(f"line {number} is not a JSON object")
            continue
        if session.seal is not None:
            bad.append(f"line {number} follows the seal")
            continue
        kind = record.get("t")
        if kind == "event":
            session.events.append(record)
        elif kind == "gap":
            session.gaps.append(record)
            bad.append(f"line {number} records lost events")
        elif kind == "seal":
            session.seal = record
        else:
            bad.append(f"line {number} has unknown record type {kind!r}")

    if torn and session.seal is not None:
        bad.append("the file continues past the seal")

    # Recompute the chain over what is here. Without a seal this still finds
    # a lost interior event.
    h = chain.H0
    for i, ev in enumerate(session.events, start=1):
        n, e, stored = ev.get("n"), _hex32(ev.get("event_hmac")), _hex32(ev.get("chain_hmac"))
        if not _is_int(n) or n != i:
            bad.append(f"event {i} is missing" if _is_int(n) and n > i else f"event numbered {n!r} is out of order")
            break
        if e is None or stored is None:
            bad.append(f"event {n} has no valid hashes")
            break
        missing = [f for f in _EVENT_FIELDS if f not in ev]
        if missing or ev["kind"] not in ("request", "response"):
            bad.append(f"event {n} lacks {', '.join(missing) or 'a valid kind'}")
            break
        h = chain.link(key, h, n, e)
        if not hmac.compare_digest(h, stored):
            bad.append(f"event {n} does not chain")
            break
        if not _content_ok(ev):
            bad.append(f"event {n} changed after it was written")
            break
    else:
        if session.seal is not None:
            count, last = session.seal.get("count"), _hex32(session.seal.get("last_hash"))
            if not _is_int(count) or count != len(session.events):
                bad.append(f"the seal counts {count!r} events; the file holds {len(session.events)}")
            elif last is None or not hmac.compare_digest(h, last):
                bad.append("the seal's hash does not match the events")

    if bad:
        session.status = "invalid"
    elif session.seal is not None:
        session.status = "sealed"
    else:
        session.status = "incomplete"
        session.reasons.append("no seal: the session is open or the gateway stopped before sealing it")
    return session
