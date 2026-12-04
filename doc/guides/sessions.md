# Session recording and replay

The session recorder saves a Claude Code conversation and its tool exchanges
in a JSON Lines file. Replay uses the recorded tool results to compare a new
prompt or model with the original. [Session format](../man5/flow-session.5)

To replay a compiled workflow, use its trace directory. [Workflow traces](using.md#inspect-and-replay-a-trace)
To check which Git commit passed, use `prove` to sign the check results and
`verify` to read the verdict. [PR receipts](proof-gate.md)

## Use the Python session CLI

In a fresh checkout, run `CFLAGS=-fPIC ./build.sh --no-test` to build the
native library. Activate a Python virtual environment and install the session
tools there from the same checkout.

```sh
python -m pip install -e 'bindings/python[gateway,replay]'
python -I -m flowd --help
python -I -m flowd sessions --help
python -I -m flowd replay --help
python -I -m flowd check --help
```

Both Python and npm install a command named `flow`. Python's command works
with sessions. The npm command works with PR receipts. Use `python -I -m flowd`
to run the installed session CLI even inside a checkout that contains the native
`flowd/` source directory. The `gateway` extra installs the dependencies for
recording, and `replay` installs those for model comparisons.
[Python build instructions](../../bindings/python/README.md#install--test) · [Package metadata](../../bindings/python/pyproject.toml)

## Record and compare sessions

Use synthetic data for recording. The `agent on claude` command changes Claude's
settings and starts a local gateway and recorder as user services. Add `--mcp`
to capture tool exchanges through a stdio proxy. Follow the capture walkthrough
to use an isolated Flow home, inspect the events and restore Claude's settings.
[Capture walkthrough](../measurements/m1.md)

List recordings with `python -I -m flowd sessions` or inspect them locally with
`python -I -m flowd view`. Pass the session files, a candidate model or prompt,
and a caps file to `replay`. Live replay calls the model and supplies the
recorded tool results.

For a release comparison, run `python -I -m flowd check`. It exits 0 for a
pass, 1 for a failed or inconclusive comparison, and 2 for setup errors. Its
`--sha` argument labels the report. On GitHub, the replay gate posts
`flow/release-gate` and the PR receipt gate posts `flow/prove`.
[Replay measurements](../measurements/m3.md) · [Release comparison sample](../../examples/release-gate/README.md)
