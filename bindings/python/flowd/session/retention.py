"""Retention: session files older than the limit are deleted.

``apply`` deletes ``$FLOW_HOME/sessions/**/*.jsonl`` files last written more
than ``days`` days ago. The recorder applies it when it starts and once a
day; ``flow retention apply`` applies it now.
"""

from __future__ import annotations

import time
from pathlib import Path

DEFAULT_DAYS = 30


def apply(home: Path, days: int = DEFAULT_DAYS, *, now: float | None = None, keep=()) -> int:
    """Delete expired session files. Returns how many. Paths in ``keep``
    (files still being written) are left alone."""
    if days < 1:
        raise ValueError("retention must be at least 1 day")
    root = Path(home) / "sessions"
    if root.is_symlink():
        raise ValueError(f"{root} is a symbolic link; retention only deletes Flow's own files")
    if not root.is_dir():
        return 0
    cutoff = (time.time() if now is None else now) - days * 86400
    keep = {Path(p) for p in keep}
    removed = 0
    for path in sorted(root.rglob("*.jsonl")):
        if path in keep or path.is_symlink():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except FileNotFoundError:
            continue
    return removed
