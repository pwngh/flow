"""The session index: a SQLite cache of what the session files say.

``$FLOW_HOME/sessions/index.sqlite`` holds one row per session file and one
per chain. Everything in it is derived from the files, so it can be deleted
and rebuilt at any time (``flow index rebuild``); ``refresh`` re-reads only
files whose size or time changed. The files stay the record.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

from .chains import derive
from .home import check_private, read_key
from .reader import UnsupportedSession, read_session

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sessions (
    file TEXT PRIMARY KEY,          -- relative to the sessions folder
    agent_session TEXT,
    status TEXT NOT NULL,           -- sealed, incomplete, invalid, unreadable
    reason TEXT,
    started_ms INTEGER,
    chains INTEGER NOT NULL,
    eligible_chains INTEGER NOT NULL,
    user TEXT,                      -- advisory: what the agent reported
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL
);
CREATE TABLE chains (
    file TEXT NOT NULL REFERENCES sessions(file) ON DELETE CASCADE,
    first_n INTEGER NOT NULL,
    prompt_id TEXT,
    status TEXT NOT NULL,           -- eligible, ineligible, rejected, incomplete
    reason TEXT,
    model TEXT,
    rounds INTEGER NOT NULL,
    tool_calls INTEGER NOT NULL,
    started_ms INTEGER,
    PRIMARY KEY (file, first_n)
);
CREATE INDEX sessions_started ON sessions (started_ms DESC);
CREATE INDEX sessions_user ON sessions (user, started_ms DESC);
CREATE INDEX sessions_user_status ON sessions (user, status, started_ms DESC);
CREATE INDEX sessions_status ON sessions (status, started_ms DESC);
CREATE INDEX chains_status ON chains (status, started_ms DESC);
"""


def index_path(home: Path) -> Path:
    return Path(home) / "sessions" / "index.sqlite"


def _uri(path: Path, mode: str) -> str:
    return f"{Path(path).absolute().as_uri()}?mode={mode}"


@contextlib.contextmanager
def _locked(home: Path, shared: bool = False):
    """One writer of the index at a time; readers share, and never see a swap."""
    fd = os.open(Path(home) / "sessions" / ".index.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextlib.contextmanager
def _reading(home: Path):
    with _locked(home, shared=True):
        db = sqlite3.connect(_uri(index_path(home), "ro"), uri=True)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()


def _ready(home: Path) -> bytes:
    """Check Flow's privacy rules, and return the key."""
    home = Path(home)
    check_private(home)
    key = read_key(home)
    root = home / "sessions"
    root.mkdir(mode=0o700, exist_ok=True)
    return key


def _started_ms(header: dict) -> int | None:
    try:
        return int(datetime.fromisoformat(header["started_at"].replace("Z", "+00:00")).timestamp() * 1000)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _rows(home: Path, key: bytes, path: Path):
    """The rows for one file, or None if it is gone (retention removed it)."""
    try:
        st = path.stat()
        return _read_rows(home, key, path, st)
    except FileNotFoundError:
        return None


def _read_rows(home: Path, key: bytes, path: Path, st):
    rel = str(path.relative_to(Path(home) / "sessions"))
    try:
        session = read_session(path, key)
    except UnsupportedSession as exc:
        return (rel, None, "unreadable", str(exc), None, 0, 0, None, st.st_size, st.st_mtime_ns), []
    started = _started_ms(session.header)
    chains = derive(session).chains
    session_row = (
        rel, (session.header.get("agent") or {}).get("session_id"), session.status,
        "; ".join(session.reasons) or None, started, len(chains), sum(c.eligible for c in chains),
        next((c.user for c in chains if c.user), None), st.st_size, st.st_mtime_ns,
    )
    chain_rows = [
        (rel, c.first_n, c.prompt_id, c.status, "; ".join(c.reasons) or None, c.model, len(c.rounds),
         len(c.tool_calls), started)
        for c in chains
    ]
    return session_row, chain_rows


def _store(db, rows) -> None:
    if rows is None:
        return
    session_row, chain_rows = rows
    db.execute("DELETE FROM sessions WHERE file = ?", (session_row[0],))
    db.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)", session_row)
    db.executemany("INSERT INTO chains VALUES (?,?,?,?,?,?,?,?,?)", chain_rows)


def _files(home: Path) -> list[Path]:
    root = Path(home) / "sessions"
    if not root.is_dir() or root.is_symlink():
        return []
    return sorted(p for p in root.rglob("*.jsonl") if not p.is_symlink())


def rebuild(home: Path) -> int:
    """Build the index from nothing. Returns the number of session files."""
    home = Path(home)
    key = _ready(home)
    with _locked(home):
        return _rebuild(home, key)


def _rebuild(home: Path, key: bytes) -> int:
    final = index_path(home)
    fd, name = tempfile.mkstemp(prefix=".index-", suffix=".sqlite", dir=final.parent)  # 0600
    os.close(fd)
    tmp = Path(name)
    try:
        db = sqlite3.connect(tmp)
        try:
            db.executescript(_SCHEMA)
            db.execute("INSERT INTO meta VALUES ('schema', ?)", (str(SCHEMA_VERSION),))
            stored = 0
            for path in _files(home):
                rows = _rows(home, key, path)
                _store(db, rows)
                stored += rows is not None
            db.commit()
        finally:
            db.close()
        journal = final.with_name(final.name + "-journal")
        if journal.exists():
            # A writer was killed mid-transaction. With the lock held, let
            # SQLite roll the old database back first, so the swap below
            # never strands a database without its journal.
            try:
                old = sqlite3.connect(final)
                try:
                    old.execute("PRAGMA schema_version").fetchone()
                finally:
                    old.close()
            except sqlite3.OperationalError:
                raise  # busy or locked: try again later; nothing is deleted
            except sqlite3.DatabaseError:
                for path in (final, journal):  # damaged past saving: off the live path, database first
                    with contextlib.suppress(FileNotFoundError):
                        path.unlink()
        os.replace(tmp, final)
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
    return stored


def refresh(home: Path) -> int:
    """Bring the index up to date: read new or changed files, drop rows of
    files that are gone. Rebuilds when there is no usable index. Returns
    how many files were read."""
    home = Path(home)
    key = _ready(home)
    with _locked(home):
        return _refresh(home, key)


def _refresh(home: Path, key: bytes) -> int:
    path = index_path(home)
    db = None
    try:
        db = sqlite3.connect(_uri(path, "rw"), uri=True)
        version = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
    except sqlite3.Error:
        version = None
    if version is None or version[0] != str(SCHEMA_VERSION):
        if db is not None:
            with contextlib.suppress(sqlite3.Error):
                db.close()
        return _rebuild(home, key)
    db.execute("PRAGMA foreign_keys = ON")
    known = {row[0]: (row[1], row[2]) for row in db.execute("SELECT file, size, mtime_ns FROM sessions")}
    read = 0
    seen = set()
    try:
        for f in _files(home):
            rel = str(f.relative_to(home / "sessions"))
            try:
                st = f.stat()
            except FileNotFoundError:
                continue  # gone: its row is dropped below
            seen.add(rel)
            if known.get(rel) != (st.st_size, st.st_mtime_ns):
                rows = _rows(home, key, f)
                if rows is None:
                    seen.discard(rel)
                    continue
                _store(db, rows)
                read += 1
        for rel in set(known) - seen:
            db.execute("DELETE FROM sessions WHERE file = ?", (rel,))
        db.commit()
    finally:
        db.close()
    return read


def sessions(home: Path, *, status: str | None = None, user: str | None = None,
             since_ms: int | None = None, limit: int = 50) -> list[dict]:
    """The latest sessions, newest first, filtered."""
    where, args = [], []
    if status:
        where.append("status = ?")
        args.append(status)
    if user:
        where.append("user = ?")
        args.append(user)
    if since_ms is not None:
        where.append("started_ms >= ?")
        args.append(since_ms)
    sql = "SELECT * FROM sessions" + (" WHERE " + " AND ".join(where) if where else "")
    sql += " ORDER BY started_ms DESC LIMIT ?"
    with _reading(home) as db:
        return [dict(r) for r in db.execute(sql, (*args, limit))]


def find(home: Path, file: str) -> dict | None:
    """The session row of one file, or None if the index does not know it."""
    with _reading(home) as db:
        row = db.execute("SELECT * FROM sessions WHERE file = ?", (file,)).fetchone()
        return dict(row) if row else None


def chains_of(home: Path, file: str) -> list[dict]:
    with _reading(home) as db:
        return [dict(r) for r in db.execute("SELECT * FROM chains WHERE file = ? ORDER BY first_n", (file,))]


def to_json(rows: list[dict]) -> str:
    return json.dumps(rows, indent=2)
