# Releasing

A release is a tag. Pushing `v<version>` runs
`.github/workflows/release.yml`. It builds and tests on Linux x86_64 and
macOS arm64, then creates the GitHub release with the files attached.

Publishing to PyPI and npm is not automated. Those steps are at the end.

## 1. Set the version

Five places hold the version. Each must equal the version you are
releasing, without the `v`.

| File | Line |
|------|------|
| `flowc/src/main.c` | `#define FLOWC_VERSION "0.1.0"` |
| `flowd/src/main.c` | `#define FLOWD_VERSION "0.1.0"` |
| `bindings/python/pyproject.toml` | `version = "0.1.0"` |
| `bindings/python/flowd/__init__.py` | `__version__ = "0.1.0"` |
| `bindings/typescript/package.json` | `"version": "0.1.0"` |

For the last one, run `npm version 0.1.0 --no-git-tag-version` in
`bindings/typescript`. It updates `package-lock.json` too.

The workflow compares all five with the tag and fails on a mismatch.
`FLOWD_VERSION` reads `0.1.0-phase1` today, so a `v0.1.0` tag fails until
that line reads `0.1.0`.

Two version strings are not checked. `mcp_server()` in
`bindings/python/flowd/contrib/mcp.py` has a default `version` argument.
`vscode-flow/package.json` has its own version.

## 2. Update the changelog

In `CHANGELOG.md`, rename `## Unreleased` to `## 0.1.0 - 2026-12-01`: the
version, then the date. The workflow uses that section as the release
notes. If it finds no section for the version, GitHub writes the notes
from the commits.

## 3. Merge, then tag

Open a pull request with the two changes and merge it. Wait for CI to
pass on `main`. Then:

```sh
git checkout main && git pull
git tag v0.1.0
git push origin v0.1.0
```

## 4. What the workflow attaches

| File | Contents |
|------|----------|
| `flow-0.1.0-linux-x86_64.tar.gz` | `bin/flowc`, `bin/flowd`, `lib/libflowd.a`, `include/flowd.h`, `share/man`, `LICENSE` |
| `flow-0.1.0-macos-arm64.tar.gz` | the same, built on macOS |
| `flowd-0.1.0-cp312-cp312-linux_x86_64.whl` | the Python binding for CPython 3.12 on Linux |
| `flowd-0.1.0-cp312-cp312-macosx_*_arm64.whl` | the Python binding for CPython 3.12 on macOS |
| `flowd-0.1.0.tgz` | `npm pack` of the TypeScript binding |
| `SHA256SUMS` | a checksum for each file above |

Before it attaches anything, the workflow:

- runs `make test` for `flowc` and `flowd`;
- unpacks the tarball, compiles and runs `examples/hello.flow` with it,
  and links a C program against `flowd.h` and `libflowd.a`;
- installs the wheel in a clean venv and runs the Python tests against it;
- runs the TypeScript tests, then installs the packed tarball in a new
  project and runs a flow.

If a build fails, no release is created. Fix the problem on `main`, then
move the tag:

```sh
git push origin :refs/tags/v0.1.0
git tag -f v0.1.0
git push origin v0.1.0
```

## What the files need

- `flowd` and both bindings load libcurl and OpenSSL's libcrypto at run
  time. On Debian and Ubuntu install `libcurl4` and `libssl3`. On macOS
  install Homebrew's `openssl@3` and `curl`.
- The Linux files are built on `ubuntu-latest`. An older glibc may not
  run them.
- The wheels are for CPython 3.12 only.
- The macOS files target the macOS version of the runner. The wheel's
  tag carries that version, so `pip` refuses it on an older macOS.
- The npm package compiles a native addon when it is installed. Its
  `binding.gyp` looks for `libflowd.a` and `flowd.h` in `../../flowd`,
  relative to the package. That path only exists in a checkout of this
  repository.

## 5. Publish to PyPI

Do these once, before the first upload:

1. Pick a project name. `flowd` on PyPI belongs to another project. Set
   the new name in `bindings/python/pyproject.toml`.
2. On pypi.org, add a pending trusted publisher: owner `pwngh`, repository
   `flow`, workflow `release.yml`.
3. Add a job to `release.yml` with `permissions: id-token: write`. It
   downloads the wheels and runs `pypa/gh-action-pypi-publish`. Trusted
   publishing only works from a workflow, so there is no token to store.
4. Make the Linux wheel a `manylinux` wheel. PyPI refuses the
   `linux_x86_64` tag. `auditwheel repair` does this and copies libcurl
   and libcrypto into the wheel. Nobody has run this for Flow yet.

Then each release uploads from the tag build.

## 6. Publish to npm

Do these once, before the first publish:

1. Pick a package name. `flowd` on npm belongs to another project. Set
   the new name in `bindings/typescript/package.json`.
2. Change `binding.gyp` so the addon builds outside a checkout. Until
   then `npm install` of the published package fails.

Then, for each release:

```sh
gh release download v0.1.0 --repo pwngh/flow --pattern 'flowd-*.tgz'
npm login
npm publish flowd-0.1.0.tgz --access public
```
