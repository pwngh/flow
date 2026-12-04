# Session recording and replay

The session recorder captures a Claude Code conversation and its tool exchanges.
Session replay uses those recorded tool results to compare a candidate prompt
or model with the original. A session is a JSON Lines file. A compiled Flow
workflow writes a trace directory. For a PR, `prove` signs a receipt for the
checks at one commit and `verify` returns the verdict. [Session format](../man5/flow-session.5) · [Workflow traces](using.md#inspect-and-replay-a-trace) · [PR receipts](proof-gate.md)

## Use the Python session CLI

Build the native library from a fresh source checkout with `CFLAGS=-fPIC ./build.sh --no-test`.
In an activated Python virtual environment, install the session tools from the
same checkout. The `-I` in the examples selects the installed module even
when your working directory contains the native `flowd/` source directory.

```sh
python -m pip install -e 'bindings/python[gateway,replay]'
python -I -m flowd --help
python -I -m flowd sessions --help
python -I -m flowd replay --help
python -I -m flowd check --help
```

The Python package also installs this CLI under the name `flow`. The root npm
package provides a different `flow` command for PR proofs. Use
`python -I -m flowd` when you mean the session CLI. The Python package's
`gateway` and `replay` extras supply the optional dependencies for recording
and model comparisons. [Python build instructions](../../bindings/python/README.md#install--test) · [Package metadata](../../bindings/python/pyproject.toml)

## Record and compare sessions

Recording currently supports synthetic data. Enabling `agent on claude` changes
Claude's settings and starts a local gateway and recorder as user services.
The optional `--mcp` captures tool exchanges through a stdio proxy. The capture
guide describes how to use an isolated Flow home, inspect the recorded events
and restore the settings. [Capture walkthrough](../measurements/m1.md)

Use `python -I -m flowd sessions` to list recordings or `python -I -m flowd view` to
inspect them locally. The replay command takes session files, a candidate model
or prompt, and a caps file. Live replay calls the model and supplies the recorded
tool results. The release comparison, `python -I -m flowd check`, returns 0 for
a pass, 1 for a failed or inconclusive comparison, and 2 for setup errors.
Its `--sha` argument labels the report. The GitHub replay gate posts
`flow/release-gate`. The PR receipt gate posts `flow/prove`.
[Replay measurements](../measurements/m3.md) · [Release comparison sample](../../examples/release-gate/README.md)
