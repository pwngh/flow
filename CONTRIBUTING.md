# Contributing

Thanks for looking. Flow is small enough to read in an afternoon, and changes
are welcome.

## Build and test

```sh
./build.sh                                   # flowc, then flowd, with their tests
python3 -m venv ~/.venvs/flow && . ~/.venvs/flow/bin/activate
(cd bindings/python && pip install -e ".[test,mcp]" && pytest)
(cd bindings/typescript && npm install && npm test)
```

[doc/guides/building.md](doc/guides/building.md) lists the toolchain and
what CI runs. [doc/guides/troubleshooting.md](doc/guides/troubleshooting.md)
covers the build problems people hit.

## What a change needs

- **C code** compiles under GCC and Clang with
  `-std=c99 -pedantic -Wall -Wextra -Werror`, and passes the sanitizer jobs.
- **A new diagnostic code** comes with a test. CI fails if a code is emitted
  and never tested (`scripts/diag_coverage.sh`).
- **A change to the IR or the trace format** updates the matching man page in
  `doc/man5/`, and keeps the output byte for byte the same for the same input.
- **A fixture** is a `.flow` file with its compiled `.ir.json` beside it.
  Compile it from the repository root so the recorded source path matches:
  `flowc/flowc path/to/name.flow -o path/to/name.ir.json`.
- **A binding change** keeps Python and TypeScript in step where both have the
  feature, or says in the README which one has it.

## Commits and pull requests

One line per commit: the area, a colon, then what changed.

```
flowd: fix memory leaks flagged by sanitize
python: add flowd/contrib/mcp (flows served as MCP tools, trace and replay)
```

Keep a pull request to one change. Attach a Flow receipt for its latest head.
The repository's `.flow/prove.json` runs the offline packaged CLI and
JavaScript receipt tests. GitHub CI reports the other checks separately.

From a trusted checkout of the committed PR head, run:

```sh
node ./bin/flow.js prove --format markdown
```

Paste the complete output, including its final HTML comment, into the PR
description. Replace it after pushing a new commit. For an external
contribution, a maintainer can generate the receipt after reviewing the code.
Keep the signing key private. Anyone can read the table on GitHub. A verifier
with the signer's key can authenticate it by running `npx --yes github:pwngh/flow
verify --repo <PR-URL>`.

## Reporting a security problem

See [SECURITY.md](SECURITY.md). Please do not describe one in a public issue.
