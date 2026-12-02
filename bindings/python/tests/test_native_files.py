"""One built flowd._flowd per package directory: build cleanup and the guard."""

import os
import shutil
import subprocess
import sys
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path

import pytest

from flowd._native_files import check_single, native_files, remove_stale

PKG_ROOT = Path(__file__).resolve().parents[1]  # bindings/python
REPO = PKG_ROOT.parents[1]

TAGGED = "_flowd.cpython-314-darwin.so"
ABI3 = "_flowd.abi3.so"


def _touch(directory, *names):
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        (directory / name).write_bytes(b"")


def _names(directory):
    return [os.path.basename(p) for p in native_files(directory)]


def test_native_files_lists_only_built_extensions(tmp_path):
    _touch(tmp_path, TAGGED, ABI3, "_flowd.so", "_flowd.cp314-win_amd64.pyd",
           "_flowd.c", "_flowd.o", "_flowdx.so", "__init__.py", "_native_files.py")
    assert _names(tmp_path) == [
        ABI3, "_flowd.cp314-win_amd64.pyd", TAGGED, "_flowd.so",
    ]
    assert native_files(tmp_path / "missing") == []


def test_remove_stale_keeps_only_the_new_build(tmp_path):
    _touch(tmp_path, TAGGED, ABI3, "_flowd.c", "_flowd.o")
    removed = remove_stale(keep=tmp_path / ABI3)
    assert [os.path.basename(p) for p in removed] == [TAGGED]
    assert _names(tmp_path) == [ABI3]
    assert (tmp_path / "_flowd.c").exists() and (tmp_path / "_flowd.o").exists()


def test_check_single_names_every_extension(tmp_path):
    _touch(tmp_path, ABI3)
    assert _names(tmp_path) == [os.path.basename(p) for p in check_single(tmp_path)]
    _touch(tmp_path, TAGGED)
    with pytest.raises(RuntimeError) as err:
        check_single(tmp_path)
    assert TAGGED in str(err.value) and ABI3 in str(err.value)
    assert "python -m flowd._cffi_build" in str(err.value)


def test_suite_refuses_to_start_with_two_extensions(tmp_path):
    """The real conftest, pointed at a package directory holding two builds."""
    pkg = tmp_path / "flowd"
    _touch(pkg, "__init__.py", TAGGED, ABI3)
    shutil.copy(PKG_ROOT / "flowd" / "_native_files.py", pkg)
    tests = tmp_path / "tests"
    tests.mkdir()
    shutil.copy(PKG_ROOT / "tests" / "conftest.py", tests)
    (tests / "test_nothing.py").write_text("def test_nothing():\n    pass\n")

    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tests)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    out = done.stdout + done.stderr
    assert done.returncode != 0, out
    assert "2 native extensions" in out and TAGGED in out and ABI3 in out
    assert "passed" not in out


def test_both_build_paths_leave_one_extension(tmp_path):
    """Build a copy of the package both ways, starting beside a stale file."""
    pytest.importorskip("setuptools")
    lib = Path(os.environ.get("FLOWD_LIB", REPO / "flowd" / "libflowd.a"))
    src = Path(os.environ.get("FLOWD_SRC", REPO / "flowd" / "src"))
    if not lib.exists():
        pytest.skip("libflowd.a is not built")

    proj = tmp_path / "python"
    shutil.copytree(PKG_ROOT / "flowd", proj / "flowd",
                    ignore=shutil.ignore_patterns("_flowd.*", "__pycache__"))
    shutil.copy(PKG_ROOT / "setup.py", proj)
    shutil.copy(PKG_ROOT / "pyproject.toml", proj)
    env = dict(os.environ, FLOWD_LIB=str(lib), FLOWD_SRC=str(src))

    def run(*args):
        done = subprocess.run([sys.executable, *args], cwd=proj, env=env,
                              capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout.strip()

    def imported():
        return run("-c", "import flowd._flowd as m; print(m.__file__)")

    # A tagged file Python would prefer, left by an earlier standalone build.
    stale = "_flowd" + EXTENSION_SUFFIXES[0]
    _touch(proj / "flowd", stale)

    run("setup.py", "-q", "build_ext", "--inplace")      # what `pip install -e .` does
    after_pip = native_files(proj / "flowd")
    assert len(after_pip) == 1, after_pip
    assert os.path.getsize(after_pip[0]) > 0
    assert os.path.samefile(imported(), after_pip[0])

    run("-m", "flowd._cffi_build")                       # the standalone build
    after_standalone = native_files(proj / "flowd")
    assert len(after_standalone) == 1, after_standalone
    assert os.path.samefile(imported(), after_standalone[0])
