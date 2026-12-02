"""Where Flow keeps its files, and the per-install key.

``FLOW_HOME`` names the folder; the default is ``~/.flow``. The folder is
private to the user (0700) and every file in it 0600.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

KEY_BYTES = 32


def flow_home() -> Path:
    value = os.environ.get("FLOW_HOME")
    return Path(value) if value else Path.home() / ".flow"


def ensure_dir(path: Path) -> Path:
    """Create ``path`` and each missing parent with mode 0700.

    Folders that already exist are left as they are.
    """
    missing = []
    p = Path(path)
    while not p.exists():
        missing.append(p)
        p = p.parent
    for p in reversed(missing):
        try:
            os.mkdir(p, 0o700)
        except FileExistsError:
            continue
        os.chmod(p, 0o700)  # the umask may have taken bits away
    return Path(path)


def key_path(home: Path) -> Path:
    return home / "key"


def read_key(home: Path) -> bytes:
    """Return the install key. Raises FileNotFoundError if none was made."""
    key = key_path(home).read_bytes()
    if len(key) != KEY_BYTES:
        raise ValueError(f"{key_path(home)} is not a {KEY_BYTES}-byte key")
    return key


def install_key(home: Path) -> bytes:
    """Return the install key, creating it (0600) the first time."""
    ensure_dir(home)
    path = key_path(home)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return read_key(home)
    # Written to a new file nobody else can open yet; a crash mid-write
    # leaves a short file, which read_key refuses.
    with os.fdopen(fd, "wb") as f:
        f.write(os.urandom(KEY_BYTES))
        f.flush()
        os.fsync(f.fileno())
    return read_key(home)


class PrivacyError(RuntimeError):
    """Flow's files are readable by others, or a setting is refused."""


def check_private(home: Path) -> None:
    """Refuse a FLOW_HOME, or anything Flow keeps in it, that others can
    read or write, or that is a symbolic link."""
    home = Path(home)
    if not home.exists() and not home.is_symlink():
        return
    paths = [home]
    for name in ("key", "config.json", "sessions", "proxy", "agents", "logs"):
        top = home / name
        paths.append(top)
        if top.is_dir() and not top.is_symlink():
            paths += sorted(top.rglob("*"))
    for path in paths:
        try:
            st = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise PrivacyError(f"{path} is a symbolic link; Flow's files must be its own")
        mode = stat.S_IMODE(st.st_mode)
        if mode & 0o077:
            raise PrivacyError(f"{path} is mode {mode:o}; others must not have access "
                               f"(chmod {'700' if stat.S_ISDIR(st.st_mode) else '600'} {path})")


def load_config(home: Path) -> dict:
    """``$FLOW_HOME/config.json``, or the defaults. Real data is refused
    until the privacy review (milestone 6)."""
    path = home / "config.json"
    try:
        config = json.loads(path.read_text())
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise PrivacyError(f"{path} must hold a JSON object")
    config.setdefault("data", "synthetic")
    config.setdefault("retention_days", 30)
    config.setdefault("redact", {})
    if config["data"] == "real":
        raise PrivacyError("recording real data is refused until Flow's privacy review; use synthetic data")
    if config["data"] != "synthetic":
        raise PrivacyError(f"{path}: data must be \"synthetic\"")
    return config
