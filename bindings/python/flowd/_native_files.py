"""Keep one built ``flowd._flowd`` extension per package directory.

The two build paths name their output differently. ``pip install`` writes
``_flowd.abi3.so``. ``python -m flowd._cffi_build`` writes a file tagged for
the running interpreter, such as ``_flowd.cpython-314-darwin.so``. Python
imports the tagged file first, so an old tagged build silently shadows a new
abi3 one. Both build paths call ``remove_stale`` after they write, and the
test suite calls ``check_single`` before it runs.

Standard library only: setup.py loads this file by path at build time.
"""

import os
import re

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))

# _flowd.so, _flowd.abi3.so, _flowd.cpython-314-darwin.so, _flowd.cp314-win_amd64.pyd
_EXTENSION = re.compile(r"^_flowd(\.[^.]+)*\.(so|pyd)$")


def native_files(package_dir=PACKAGE_DIR):
    """Every built extension in ``package_dir``, as sorted absolute paths."""
    package_dir = os.path.abspath(package_dir)
    if not os.path.isdir(package_dir):
        return []
    return [
        os.path.join(package_dir, name)
        for name in sorted(os.listdir(package_dir))
        if _EXTENSION.match(name)
    ]


def remove_stale(keep):
    """Delete every built extension beside ``keep`` and return what was removed."""
    keep = os.path.abspath(keep)
    removed = []
    for path in native_files(os.path.dirname(keep)):
        if path != keep:
            os.remove(path)
            removed.append(path)
    return removed


def check_single(package_dir=PACKAGE_DIR):
    """Raise RuntimeError when ``package_dir`` holds more than one extension."""
    found = native_files(package_dir)
    if len(found) > 1:
        names = ", ".join(os.path.basename(p) for p in found)
        raise RuntimeError(
            f"{len(found)} native extensions in {os.path.abspath(package_dir)}: "
            f"{names}. Python imports only one of them and it may be a stale "
            "build. Rebuild with `python -m flowd._cffi_build` or "
            "`pip install -e .` (each removes the others), or delete all but "
            "the one you just built."
        )
    return found
