"""Where Flow keeps its files, and the per-install key.

``FLOW_HOME`` names the folder; the default is ``~/.flow``. The folder is
private to the user (0700) and every file in it 0600.
"""

from __future__ import annotations

import os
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
