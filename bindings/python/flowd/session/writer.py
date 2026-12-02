"""Write one session file (``flow-session(5)``).

One JSON object per line: a header, then events (and gap records, if the
recorder knows it lost something), then the seal the gateway sent. The file
is appended to, each record handed to the OS as one write, and synced to
disk after the seal.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

from . import jcs
from .home import ensure_dir

FORMAT = "flow-session"
VERSION = 1

_SAFE_KEY = re.compile(r"[A-Za-z0-9._-]{1,64}")


def session_path(home: Path, agent_session: str, when: datetime | None = None) -> Path:
    """``<home>/sessions/<yyyy>/<mm>/<dd>/<agent session key>-<12 hex>.jsonl``.

    The agent session key comes from a request header, so anything that is
    not a short plain name is replaced by its SHA-256 prefix.
    """
    when = when or datetime.now(timezone.utc)
    key = agent_session
    if not _SAFE_KEY.fullmatch(key) or key in (".", ".."):
        key = "h" + hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:32]
    folder = home / "sessions" / f"{when:%Y}" / f"{when:%m}" / f"{when:%d}"
    return folder / f"{key}-{secrets.token_hex(6)}.jsonl"


def content_sha256(content) -> str:
    return hashlib.sha256(jcs.canonical(content)).hexdigest()


def _line(record: dict) -> bytes:
    return jcs.canonical(record) + b"\n"


class SessionWriter:
    """Appends records to a new session file.

    ``header`` holds the header's fields; ``t``, ``format`` and ``version``
    are filled in. Call ``event`` for each event, ``gap`` for a known loss,
    and ``seal`` last. ``close`` without ``seal`` leaves the file incomplete.
    """

    def __init__(self, path: Path, header: dict):
        ensure_dir(Path(path).parent)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600)
        self.path = Path(path)
        # Unbuffered: a record reaches the OS when it is written, so an idle
        # session loses nothing if the process dies.
        self._file = os.fdopen(fd, "wb", buffering=0)
        self._sealed = False
        self._write({**header, "t": "header", "format": FORMAT, "version": VERSION})

    def event(self, record: dict) -> None:
        """Append an event. ``record`` has every event field but ``t`` and
        ``content_sha256``, which are computed here from ``content``."""
        self._write({**record, "t": "event", "content_sha256": content_sha256(record["content"])})

    def gap(self, record: dict) -> None:
        self._write({**record, "t": "gap"})

    def seal(self, count: int, last_hash: str) -> None:
        self._write({"t": "seal", "count": count, "last_hash": last_hash})
        self._sealed = True
        os.fsync(self._file.fileno())
        self._file.close()

    def close(self) -> None:
        self._file.close()

    @property
    def sealed(self) -> bool:
        return self._sealed

    def _write(self, record: dict) -> None:
        if self._file.closed:
            raise ValueError("session file is closed")
        data = memoryview(_line(record))
        try:
            while data:
                n = self._file.write(data)
                if not n:
                    raise OSError("session file write made no progress")
                data = data[n:]
        except BaseException:
            # A torn line must stay the last one: nothing more is appended.
            self._file.close()
            raise
