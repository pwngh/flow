"""The session index: rebuilt from the files, refreshed as they change,
queried fast. Synthetic data only."""

import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from sessions import KEY, Sim, body, sse, text, tool_result, tool_use, user  # noqa: E402

from flowd.session import index  # noqa: E402

PKG = Path(__file__).resolve().parents[2]


def _home(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "key").write_bytes(KEY)
    os.chmod(home / "key", 0o600)
    return home


def _record(home, session, *, user_id=None, lose=False, seal=True):
    sim = Sim(home, session=session)
    sim.file = session[-6:].rjust(12, "0")
    meta = {"metadata": {"user_id": user_id}} if user_id else {}
    call = tool_use("toolu_1", "lookup_employee", {"id": "E-17"})
    sim.call(body([user("Is E-17 on leave?")], **meta), sse([call], "tool_use"))
    sim.call(body([user("Is E-17 on leave?"), {"role": "assistant", "content": [call]},
                   {"role": "user", "content": [tool_result("toolu_1", "yes")]}], **meta), sse([text("Yes.")]))
    if lose:
        sim.lose()
    if seal:
        sim.seal()
    return sim


def test_rebuild_from_the_files(tmp_path):
    home = _home(tmp_path)
    _record(home, "sess-a", user_id="synthetic-user-1")
    _record(home, "sess-b", lose=True)
    _record(home, "sess-c", seal=False)
    assert index.rebuild(home) == 3
    rows = {r["agent_session"]: r for r in index.sessions(home)}
    assert rows["sess-a"]["status"] == "sealed" and rows["sess-a"]["eligible_chains"] == 1
    assert rows["sess-a"]["user"] == "synthetic-user-1"
    assert rows["sess-b"]["status"] == "invalid" and "lost" in rows["sess-b"]["reason"]
    assert rows["sess-c"]["status"] == "incomplete" and rows["sess-c"]["eligible_chains"] == 0
    (chain,) = index.chains_of(home, rows["sess-a"]["file"])
    assert (chain["status"], chain["rounds"], chain["tool_calls"]) == ("eligible", 2, 1)
    assert [r["agent_session"] for r in index.sessions(home, status="sealed")] == ["sess-a"]
    assert [r["agent_session"] for r in index.sessions(home, user="synthetic-user-1")] == ["sess-a"]
    assert stat.S_IMODE(os.stat(index.index_path(home)).st_mode) == 0o600


def test_refresh_reads_only_what_changed(tmp_path):
    home = _home(tmp_path)
    a_path = _record(home, "sess-a").path()
    assert index.refresh(home) == 1  # no index yet: built
    assert index.refresh(home) == 0  # nothing changed
    _record(home, "sess-b")
    assert index.refresh(home) == 1
    a_path.unlink()
    index.refresh(home)
    assert [r["agent_session"] for r in index.sessions(home)] == ["sess-b"]
    # The index is only a cache: deleting it loses nothing.
    index.index_path(home).unlink()
    index.refresh(home)
    assert [r["agent_session"] for r in index.sessions(home)] == ["sess-b"]


def test_lookups_use_indexes(tmp_path):
    home = _home(tmp_path)
    _record(home, "sess-a")
    index.rebuild(home)
    db = sqlite3.connect(index.index_path(home))
    for sql, args in (("SELECT * FROM sessions WHERE user = ? ORDER BY started_ms DESC LIMIT 50", ("u",)),
                      ("SELECT * FROM sessions WHERE status = ? ORDER BY started_ms DESC LIMIT 50", ("sealed",)),
                      ("SELECT * FROM sessions ORDER BY started_ms DESC LIMIT 50", ()),
                      ("SELECT * FROM sessions WHERE user = ? AND status = ? ORDER BY started_ms DESC LIMIT 50",
                       ("u", "sealed")),
                      ("SELECT * FROM chains WHERE file = ? ORDER BY first_n", ("f",))):
        plan = " ".join(str(r[-1]) for r in db.execute("EXPLAIN QUERY PLAN " + sql, args))
        assert "USING INDEX" in plan or "USING PRIMARY KEY" in plan or "USING COVERING INDEX" in plan, (sql, plan)


def test_flow_sessions_and_index_rebuild(tmp_path):
    home = _home(tmp_path)
    _record(home, "sess-a")
    env = {**os.environ, "FLOW_HOME": str(home)}
    run = lambda *a: subprocess.run([sys.executable, "-m", "flowd", *a], capture_output=True, text=True,  # noqa: E731
                                    env=env, cwd=PKG, timeout=60)
    out = run("index", "rebuild")
    assert out.returncode == 0 and "indexed 1 session file" in out.stdout
    out = run("sessions", "--json")
    assert out.returncode == 0 and json.loads(out.stdout)[0]["agent_session"] == "sess-a"
    out = run("sessions", "--status", "invalid")
    assert out.returncode == 0 and "no sessions" in out.stdout


def test_a_file_that_vanishes_mid_scan_is_skipped(tmp_path, monkeypatch):
    home = _home(tmp_path)
    gone = _record(home, "sess-a").path()
    _record(home, "sess-b")
    real = index._read_rows

    def vanish(h, key, path, st):
        if path == gone:
            path.unlink()
            raise FileNotFoundError(path)
        return real(h, key, path, st)

    monkeypatch.setattr(index, "_read_rows", vanish)
    assert index.rebuild(home) == 1
    assert [r["agent_session"] for r in index.sessions(home)] == ["sess-b"]


def test_rebuild_refuses_a_home_that_is_not_private(tmp_path):
    import pytest

    from flowd.session.home import PrivacyError

    home = _home(tmp_path)
    _record(home, "sess-a")
    os.chmod(home, 0o755)
    with pytest.raises(PrivacyError):
        index.rebuild(home)
    assert not index.index_path(home).exists()


def test_odd_characters_in_the_home_path(tmp_path):
    home = tmp_path / "a?b#c%20d"
    home.mkdir(mode=0o700)
    (home / "key").write_bytes(KEY)
    os.chmod(home / "key", 0o600)
    _record(home, "sess-a")
    index.rebuild(home)
    assert [r["agent_session"] for r in index.sessions(home)] == ["sess-a"]


def test_rebuild_after_a_killed_writer(tmp_path):
    home = _home(tmp_path)
    _record(home, "sess-a")
    index.rebuild(home)
    db_path = index.index_path(home)
    # A writer killed mid-transaction leaves a hot journal beside the database.
    child = (
        "import os, sqlite3, sys\n"
        "db = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "db.execute('PRAGMA cache_size = 1')\n"
        "db.execute('BEGIN')\n"
        "db.executemany('INSERT INTO meta VALUES (?, ?)', [(f'k{i}', 'x' * 500) for i in range(2000)])\n"
        "os._exit(9)\n"
    )
    subprocess.run([sys.executable, "-c", child, str(db_path)], check=False)
    journal = db_path.with_name("index.sqlite-journal")
    assert journal.exists()
    index.rebuild(home)
    assert not journal.exists()
    assert [r["agent_session"] for r in index.sessions(home)] == ["sess-a"]
    db = sqlite3.connect(db_path)
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.execute("SELECT count(*) FROM meta").fetchone()[0] == 1
