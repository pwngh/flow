# Releasing

A release is a tag. Pushing `v<version>` runs
`.github/workflows/release.yml`. It builds and tests on Linux x86_64 and
macOS arm64, creates the GitHub release with the files attached, and
uploads the Python files to PyPI as `pwngh-flow`.

The GitHub release is the release. PyPI is the one registry Flow publishes
to. npm is not used; see [npm](#npm) at the end.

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

The workflow compares all five with the tag and fails on a mismatch. On a
pull request it only warns.

Two version strings are not checked. `mcp_server()` in
`bindings/python/flowd/contrib/mcp.py` has a default `version` argument.
`vscode-flow/package.json` has its own version.

## 2. Update the changelog

In `CHANGELOG.md`, rename `## Unreleased` to `## 0.1.0 - 2026-12-01`: the
version, then the date. The workflow uses that section as the release
notes and adds a list of the files and the systems each one is for. If it
finds no section for the version, GitHub writes the notes from the
commits.

## 3. Merge, then tag

Open a pull request with the two changes and merge it. Wait for CI to
pass on `main`. Then:

```sh
git checkout main && git pull
git tag -a v0.1.0 -m v0.1.0
git push origin v0.1.0
```

Watch the run with `gh run watch`. When it is done, give the release a
title that says what the version is, in the form
`v0.1.0 - <a short plain summary>`:

```sh
gh release edit v0.1.0 --title "v0.1.0 - <summary>"
```

## 4. What the workflow attaches

| File | Contents |
|------|----------|
| `flow-0.1.0-linux-x86_64.tar.gz` | `bin/flowc`, `bin/flowd`, `lib/libflowd.a`, `include/flowd.h`, `share/man`, `LICENSE` |
| `flow-0.1.0-macos-arm64.tar.gz` | the same, built on macOS |
| `pwngh_flow-0.1.0-cp312-abi3-manylinux_*_x86_64.whl` | the Python binding for CPython 3.12 and newer on Linux, with OpenSSL's libcrypto inside |
| `pwngh_flow-0.1.0-cp312-abi3-macosx_*_arm64.whl` | the Python binding for CPython 3.12 and newer on macOS |
| `pwngh_flow-0.1.0.tar.gz` | the Python source distribution, with the runtime's C sources |
| `flowd-0.1.0.tgz` | `npm pack` of the TypeScript binding |
| `SHA256SUMS` | a checksum for each file above |

The two wheels and the source distribution are also uploaded to PyPI, once
the GitHub release exists.

Before it attaches anything, the workflow:

- runs `make test` for `flowc` and `flowd`;
- unpacks the tarball, compiles and runs `examples/hello.flow` with it,
  and links a C program against `flowd.h` and `libflowd.a`;
- installs the wheel in clean venvs on CPython 3.12 and 3.14 and runs the
  Python tests against it;
- installs the source distribution in a clean venv outside the checkout,
  which compiles the bundled C sources, and runs a flow with it;
- runs `twine check` on the wheels and the source distribution;
- runs the TypeScript tests, then installs the packed tarball in a new
  project with `FLOWD_PREFIX` set to the unpacked tarball, and runs a flow.

If a build fails, no release is created and nothing is uploaded. Fix the
problem on `main`, delete the tag and any draft release it left, then tag
again:

```sh
git push origin :refs/tags/v0.1.0
git tag -d v0.1.0
git tag -a v0.1.0 -m v0.1.0
git push origin v0.1.0
```

PyPI never accepts the same file twice. If the upload succeeded and a
later step failed, release the fix as a new version.

## What the files need

- `flowd` and the macOS wheel load libcurl and OpenSSL's libcrypto at run
  time, and the TypeScript addon is linked against both when it is
  installed. On Debian and Ubuntu install `libcurl4` and `libssl3`. On
  macOS install Homebrew's `openssl@3` and `curl`. The Linux wheel carries
  its own libcrypto and does not load libcurl.
- The Linux files are built on `ubuntu-latest`. The release notes name its
  glibc; an older glibc may not run the tarball. The wheel's tag names the
  oldest glibc it runs on.
- The macOS files target the macOS version of the runner. The wheel's tag
  carries that version, so `pip` refuses it on an older macOS.
- Where no wheel fits, `pip install pwngh-flow` builds the source
  distribution. That needs a C compiler and the libcurl and OpenSSL
  development files.
- The npm package compiles a native addon when it is installed. Outside a
  checkout it needs `FLOWD_PREFIX` set to a directory with
  `lib/libflowd.a` and `include/flowd.h`, such as an unpacked tarball.

## PyPI

The distribution is `pwngh-flow`; the import name is `flowd`. The `flowd`
project on PyPI is an unrelated package.

Uploads use trusted publishing, so no token is stored. The `publish-pypi`
job runs only on a pushed `v*` tag, after the GitHub release is created,
in the `pypi` environment with `id-token: write`. On pypi.org the project
has a trusted publisher with these values, which must stay in step with
the workflow:

| Field | Value |
|------|-------|
| Owner | `pwngh` |
| Repository | `flow` |
| Workflow | `release.yml` |
| Environment | `pypi` |

## npm

The TypeScript binding is not published. `bindings/typescript/package.json`
says `"private": true`, so `npm publish` refuses it. The name `flowd` on
npm belongs to another project. If the binding is ever published,
`@pwngh/flowd` is free. To publish it, set that name and remove `"private"`
in a checkout of the release tag, then run `npm publish --access public` in
`bindings/typescript`. The tarball attached to a release still carries
`"private": true`, so it cannot be published as is.
