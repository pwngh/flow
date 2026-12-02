# Milestone 2b: the MCP proxy against a reference server, measured

Flow's build plan (`BUILD.md` section 4.2, kept outside this repository) asks for the stdio proxy to pass server-initiated requests, cancellation and changing tool lists against a reference MCP server, and for one manual run against `@modelcontextprotocol/server-everything`. The automated tests use a server built on the MCP Python SDK (`bindings/python/tests/proxy/test_stdio.py`). This page records that manual run, made on December 2, 2026. Everything below was observed by one run of the measuring script, unless a line says otherwise.

| Check | Observed |
| --- | --- |
| Protocol revision negotiated through the proxy | `2025-11-25` |
| Tool calls through the proxy | `echo` answered `Echo: synthetic hello`; `get-sum` with 2 and 3 answered `The sum of 2 and 3 is 5.` |
| Same answers direct and through the proxy | 50 fixed `echo` and `get-sum` calls, run once straight to the server and once through the proxy, gave identical answers once compared as normalized JSON |
| Sampling, started by the server | The client got `sampling/createMessage` and answered it. The tool's result, not an error, quotes that answer: `"text": "synthetic answer"` |
| Elicitation, started by the server | The client got `elicitation/create` and declined. The tool's result reads "User declined to provide the requested information" and quotes `"action": "decline"` |
| Progress, then cancellation | The client got one `notifications/progress` for its token, then sent `notifications/cancelled`. No reply to the cancelled call was among the messages received in the 6 seconds after the next `tools/list` answer |
| Tool-list notifications | The client got four `notifications/tools/list_changed`, the same count the record shows, and a second `tools/list` was answered. The server's tool list was the same 19 tools both times, so this shows the notifications pass through, not a list whose contents changed |
| The view-only record | The real recorder (`flow recorder` code, in-process) wrote one `flow-proxy` file. Details below |
| Added latency, `echo` round trips | p50 74 and 83 µs, p99 102 and 108 µs, in two runs. Section 4.2 sets the target under 1 ms |

## The record

The record holds the messages of the protocol exchange above. The latency and same-answer runs that followed are separate proxy runs, each with its own record file, and those files were not checked.

- Two tool lists of 19 tools each. In both, every tool's hints are the four hint fields of the `annotations` the server sent, where present, with the same values and none added.
- Five tool calls: `echo`, `get-sum`, `trigger-sampling-request`, `trigger-elicitation-request` and `trigger-list-changed`. The cancelled call has no call record; no reply to it was observed.
- The `echo` record holds the arguments `{"message": "synthetic hello"}` and the result text `Echo: synthetic hello`. The `get-sum` record holds `{"a": 2, "b": 3}` and `The sum of 2 and 3 is 5.`
- No gaps. The end record is complete: 28 messages, exit code 0.
- Counts: `initialize` 1, `notifications/initialized` 1, `tools/list` 2, `tools/call` 6, `sampling/createMessage` 1, `elicitation/create` 1, `notifications/progress` 1, `notifications/cancelled` 1, `notifications/tools/list_changed` 4, responses 10.
- No `sessions` folder existed under the temporary `FLOW_HOME` when checked.

## What was run

The script checked and printed these before it started:

- **Package:** `@modelcontextprotocol/server-everything` 2.4.0, resolved from `https://registry.npmjs.org/@modelcontextprotocol/server-everything/-/server-everything-2.4.0.tgz`.
  - Lockfile integrity: `sha512-UmDlgGHtETDRXDlnOGZtBCLkfY8Gjq45RsyJ0i3qMbfculso+nK33n5bJahAzL68Gi80BZqdhzE/lCiUG3HCBA==`. The script compared this string and would have stopped on any other value.
  - The lockfile lists 82 packages.
- **Flow:** the proxy and recorder at commit `e38691e`, with no uncommitted changes under `bindings/python`.
- **Machine:** an Apple M1 Max on macOS 27.2.1, with Node v22.23.0 and Python 3.14.6.

Reported, not checked by the script:
- The run date is December 2, 2026.
- npm checked the downloaded tarball against that integrity value at install.
- The package was installed with `npm install --save-exact --ignore-scripts` into a scratch folder outside the repository. It is not a dependency of Flow.
- The machine has 32 GB of memory.

The server ran as `node dist/index.js stdio` behind `python -m flowd.proxy.stdio --server everything --` (shorthand for the script's commands). The script started those processes with an environment of only `PATH`, a temporary `HOME`, a temporary `FLOW_HOME` and `PYTHONPATH`; the proxy passes its environment to the server unchanged. All data was synthetic. The `get-env` tool, which returns the server's environment, was not called.

The client was a short Python script that speaks JSON-RPC over stdio, kept outside the repository. In order, it sent:
1. `initialize`, with sampling and elicitation capabilities, then `tools/list`.
2. `echo` and `get-sum`.
3. `trigger-sampling-request`, then answered the server's `sampling/createMessage`.
4. `trigger-elicitation-request`, then declined the server's `elicitation/create`.
5. `trigger-long-running-operation` with a progress token. After the first progress notification, it sent `notifications/cancelled`.
6. `trigger-list-changed`, then `tools/list` again.

## Latency

Each run sent 3,000 `echo` calls with a 200-character message, one at a time. Each run went once straight to the server, then once through the proxy with the recorder listening. A round trip is timed from writing a request to reading its answer, so it includes the client's own writing and JSON parsing. "Added" is the proxied percentile minus the direct one, not a per-call difference. The script subtracts the unrounded values, so a difference can be 1 µs off the columns shown.

| Run | Direct p50 (µs) | Direct p99 (µs) | Proxied p50 (µs) | Proxied p99 (µs) | Added p50 (µs) | Added p99 (µs) |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 57 | 175 | 132 | 277 | 74 | 102 |
| 2 | 56 | 167 | 139 | 275 | 83 | 108 |

This is the round-trip overhead observed on one machine with the recorder listening, for a small message. It does not split that overhead between the extra process and the copy to the recorder. It includes no model or agent time.
