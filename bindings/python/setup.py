"""Build shim: compile the cffi extension that static-links libflowd.a.

All metadata lives in pyproject.toml; this file exists only to pass
``cffi_modules`` to setuptools, which cffi's build integration reads to
build flowd._flowd from flowd/_cffi_build.py during install.

It also keeps one built extension per directory. An in-place build (which
``pip install -e .`` is) writes ``flowd/_flowd.abi3.so`` beside the sources,
and Python would still import an older interpreter-tagged ``_flowd.*.so``
left there by ``python -m flowd._cffi_build``. So the other variants are
removed after each write.
"""

import importlib.util
import os

from setuptools import setup
from setuptools.command.build_ext import build_ext

_HERE = os.path.dirname(os.path.abspath(__file__))


def _native_files():
    # Loaded by path: the package is not importable while it is being built.
    spec = importlib.util.spec_from_file_location(
        "_flowd_native_files", os.path.join(_HERE, "flowd", "_native_files.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class build_one_ext(build_ext):
    def run(self):
        super().run()
        written = list(self.get_outputs())
        if self.inplace:
            build_py = self.get_finalized_command("build_py")
            for ext in self.extensions:
                fullname = self.get_ext_fullname(ext.name)
                package = fullname.rpartition(".")[0]
                written.append(os.path.join(
                    build_py.get_package_dir(package),
                    os.path.basename(self.get_ext_filename(fullname)),
                ))
        native = _native_files()
        for path in written:
            if os.path.exists(path):
                for stale in native.remove_stale(keep=path):
                    self.announce(f"removed stale extension {stale}", level=2)


# The extension uses only the stable ABI (cffi builds it with
# Py_LIMITED_API), so one wheel serves CPython 3.12 and newer.
setup(
    cffi_modules=["flowd/_cffi_build.py:ffibuilder"],
    cmdclass={"build_ext": build_one_ext},
    options={"bdist_wheel": {"py_limited_api": "cp312"}},
)
