"""The keyed hash chain over a session's events.

The gateway numbers every event of one agent session from 1 and, when it sees
the event, computes

    e_n = HMAC-SHA256(k, event bytes)
    h_n = HMAC-SHA256(k, h_{n-1} || uint64_be(n) || e_n),  h_0 = 32 zero bytes

with ``k`` the per-install key. The seal carries the gateway's ``count`` and
``h_count``. A reader recomputes ``h_1 .. h_count`` from the stored ``n`` and
``e_n`` values, so a lost event anywhere breaks the seal. Hashes are written
as lowercase hex.
"""

from __future__ import annotations

import hashlib
import hmac

H0 = bytes(32)


def event_hash(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def event_mac(key: bytes):
    """An ``e_n`` to feed in pieces (``update``), for bytes that stream past."""
    return hmac.new(key, digestmod=hashlib.sha256)


def link(key: bytes, prev: bytes, n: int, e: bytes) -> bytes:
    if n < 1:
        raise ValueError("event numbers start at 1")
    return hmac.new(key, prev + n.to_bytes(8, "big") + e, hashlib.sha256).digest()


class Chain:
    """One agent session's numbering and running hash."""

    def __init__(self, key: bytes):
        self._key = key
        self.count = 0
        self.last = H0

    def add(self, e: bytes) -> tuple[int, bytes]:
        """Number the next event and advance the hash. Returns (n, h_n)."""
        self.count += 1
        self.last = link(self._key, self.last, self.count, e)
        return self.count, self.last
