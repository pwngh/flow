# Changelog

## Unreleased

### Added

- Use the same proof runner through `npx flow` with a local install, the GitHub package, or the agent skills. `flowd doctor` checks proof readiness. Setup follows a committed policy through a live proof and receipt verification.

- `flowd prove --format markdown` emits a copyable PR block with command timings, exit codes, a receipt digest and the sealed payload. The release gate’s receipt mode verifies that block against the protected policy and current PR head and posts `flow/prove`.

- The setup and prove skills configure repository checks for Claude Code and Codex. `flowd prove` runs the committed commands on a fresh checkout and seals their exit codes and output digests. `flowd verify` checks the receipt against the current commit. Both proof commands are included in the standalone Python runner.

- `flowc` compiles a `.flow` file to a JSON IR (`-o <file>`, standard output by default); the same source gives the same bytes when `SOURCE_DATE_EPOCH` is set to the same value.
- A `.flow` file declares record and sum types, tools and flows; `flow(5)` is the language reference and lists the pipeline stages.
- `effect` is required on every tool and is one of `pure`, `deterministic`, `model("id")` or `mutation`; a tool without it is refused with `E198`.
- Flow bodies chain pipeline stages with `|`, branch with `match`, `if … then … else` and `try … else`, and call other flows.
- `flowc --check-only` validates a file without writing IR; `--dump=<stage>` prints the result of one compiler stage.
- `flowc` diagnostics carry a stable code (`file:line:col: severity[CODE]: message`); `-fdiagnostics-format=json` prints them as JSON, and `-fmax-errors=<n>` sets the limit (default 1).
- `libflowc.a` runs the compiler in process (`flowc_compile_source`, `flowc_compile_file`, `flowc_check` in `api.h`).
- `flowd run <ir.json>` executes a flow against stub tools and writes a trace (`--flow`, `--input`, `--trace-dir`, default `./traces`).
- `libflowd.a` runs a flow with host tools: `flowd_load_ir`, `flowd_register_tool`, then `flowd_run`; `flowd.h` and `libflowd(3)` document the C API.
- Each run writes `<trace-dir>/<flow>/<execution_id>/` with a manifest, one record per node and content-addressed values; `flow-trace(5)` is the layout.
- A trace is byte-identical for the same IR, input and tool results when `SOURCE_DATE_EPOCH` and `FLOWD_EXECUTION_ID_SUFFIX` are set to the same values.
- Reading a trace never changes it; `FLOWD_AUDIT_LOG` names a file outside every trace where each read appends one JSON line.
- `flowd_replay` re-executes a recorded run into a new trace; with a model id it invokes only the model calls again, on the recorded inputs. A `mutation` is never invoked again.
- `flowd diff <a> <b>` reports the per-node differences between two traces as JSON; `flowd replay <a> <b>` strictly compares two existing traces, without running the flow, and exits 1 on any difference.
- `flowd trace <trace_dir>` prints one recorded run step by step; `--json` prints its manifest and node records.
- `flowd rerun <ir.json> <trace_dir>` re-executes a recorded run into a new trace with every step restored; `--model` runs the model steps again on another model, which from the command line must be a `claude-*` id with `ANTHROPIC_API_KEY` set.
- `flowd eval <ir.json> <traces_dir>` re-executes every recorded run under a directory and reports the runs and steps that changed; it exits 0 when no replayed run changed, 1 when one did, and 2 when a run could not be replayed.
- `flowd_last_execution_id` returns the execution id of the trace the last run, resume or replay wrote (`Runtime.last_execution_id` in Python, `Runtime.lastExecutionId` in TypeScript).
- `flowd_run` returns a suspension token when a flow reaches `await_human_approval`; `flowd_resume` continues it in a new trace linked by `resumed_from`, runs the steps after the gate, and leaves the suspended trace unchanged.
- `flowd_resume` takes an opaque `<flow>/<execution_id>/<suspension_id>` token, looks it up under the runtime's trace directory (`flowd_set_trace_dir`), and resumes it once; a second resume fails with `R159`.
- `flowd_register_tool` and `flowd_register_model` refuse a signature that does not match the IR with `R153` (a `NULL` signature skips the check); the Python binding derives one from each method, and the TypeScript binding takes a `signatures` option.
- `flowd_register_provider` routes model calls to a provider adapter; the gateway applies the tool's `retry` clause and caches repeated requests in memory.
- `flowd_set_budget` (`Runtime.set_budget` in Python) sets token, cost and model-time limits for a run; the model call that goes past one stops the run with `R161`, which `try/else` does not catch.
- `flowd_cancel` stops a run at the next binding (`R160`).
- `flowd_set_redactor` passes tool inputs and outputs and the flow's input and output through a host callback before they are written to a trace.
- `anthropic_adapter` (`flowd/src/adapters/anthropic.h`) serves model ids that start with `claude-` through the Messages API.
- `load_ir` in the Python binding returns an abstract class with one method per tool; `Runtime` runs the flow with an instance of it.
- `Runtime.run` returns the output or a `Suspension`; `Runtime.resume` hands a decision to a suspended run.
- `Runtime.replay` re-executes a recorded run (`model=` names another model); `diff_traces` reports the nodes that changed, and `open_trace` reads one trace.
- `open_trace` and the TypeScript `openTrace` return tool arguments exactly as recorded; an argument such as `{"hash": ...}` is never read as a stored value.
- `secret_redactor` replaces known credential shapes with `[REDACTED]` before a trace is written (`Runtime.set_redactor`).
- `anthropic_provider` (`flowd.contrib.anthropic`, extra `anthropic`) serves every `model` tool with Claude; the output schema comes from the tool's declared type, and token counts go into the trace.
- `idempotent` (`flowd.serve`) wraps a tool; a repeated call with the same key returns the first result without calling it again.
- `Pending` (`flowd.serve`) parks a suspension token in a `Store` and resumes it from another process; `MemoryStore` and `FileStore` implement `Store`.
- `mcp_server` (`flowd.contrib.mcp`, extra `mcp`, which needs `mcp` 2.1 or newer) serves each flow as one MCP tool; the schemas come from the flow's types, and `readOnlyHint` is false for a flow that can reach a `mutation`.
- `flow_trace`, `flow_replay` and `flow_resume` are MCP tools that read a recorded run, re-execute it, and resume a suspended one.
- `flow` is the command `pwngh-flow` installs (`flow --version`, `flow --help`); the C runtime's command stays `flowd`.
- `read_session` (`flowd.session`) reads a `flow-session(5)` file and reports it `sealed`, `incomplete` or `invalid`; the seal must match a keyed hash chain over every event.
- `flow gateway` forwards Anthropic Messages API calls from 127.0.0.1 to `--upstream` byte for byte, streaming as bytes arrive; it numbers and hash-chains every event per agent session, copies it to the recorder socket without waiting, and seals each session when it is idle for 30 minutes or the gateway stops.
- `python -m flowd.proxy.stdio --server <name> -- <command>` runs a stdio MCP server behind a proxy that passes every line through unchanged (MCP 2025-11-25) and copies it to a recorder socket without waiting on it.
- `flow recorder` writes the proxy's copies to a view-only record under `FLOW_HOME/proxy/` (`ProxyRecord`, `flowd.proxy.record`): tool lists with their four hints as given, and each tool call with its arguments and result; it is never merged into a session.
- `flow recorder` writes the gateway's copies to `flow-session(5)` files, with each streamed answer assembled and its usage kept as reported; a copy that is missing or fails its hash check is written as a gap.
- `derive` (`flowd.session.chains`) finds the single-message chains in a session, links each `tool_use` to its `tool_result` by id, and marks each chain `eligible`, `ineligible`, `rejected` or `incomplete` with the reason.
- `estimate_cost` (`flowd.money`) prices model calls from exact usage and a user-supplied `PriceTable`: tokens times price summed over every category of every call, divided once and rounded once (`halfEven`); a missing usage, model or price makes the cost `unknown`, never zero.
- `flowd.money.core` carries `@pwngh/money` 0.3.0's `exp`, `div`, `muldiv`, `enc` and `dec` rules and passes their conformance vectors, vendored under `conformance/money/` with a `PIN`.
- `estimateCost` and `priceTableFromBytes` in the TypeScript binding give the same costs as Python on `conformance/money/cost.cases.json`, using `@pwngh/money` pinned to exactly 0.3.0.
- `label_tool` (`flowd.session.labels`) labels a tool definition `read`, `change` or `unknown` for display, with its source: a label a person accepted for that exact definition (`user`), Claude Code's own tools or words in the name or the description's first sentence (`name`, rules in `label_rules.json`), or none; labels never grant permission or decide the gate.
- The recorder redacts every event before it is written: credential shapes, `redact.patterns` and `redact.keys` from `$FLOW_HOME/config.json`, and denied headers become `[redacted:<kind>:<hmac8>]`; each event lists the parts redaction changed.
- `flow gateway` and `flow recorder` refuse a `FLOW_HOME` holding anything others can read or a symbolic link, and log only fixed messages, never payloads.
- `flow retention apply` deletes session files older than `retention_days` (default 30); the recorder applies it at start and daily.
- `config.json` with `"data": "real"` is refused; only synthetic data is recorded until the privacy review.
- `flow agent on claude` starts the gateway and recorder as user services and points Claude Code's `env.ANTHROPIC_BASE_URL` at the gateway, keeping any earlier value as the upstream; `flow agent off claude` restores the original `settings.json` bytes, or shows the difference and changes nothing if the file was edited; `flow agent status claude` reports both services and today's sessions.
- `flow agent on claude --mcp` also starts this folder's stdio MCP servers (user, local and project scope) behind the proxy, through `claude mcp remove` and `claude mcp add-json`; a project server gets a local entry, so `.mcp.json` is never written, and `flow agent off claude` puts each entry back only if it is unchanged.
- `scripts/measure_gateway.py` measures the latency the gateway adds to streamed calls, and `scripts/check_capture.py` reports seals, chains, linked tool calls and planted values for a capture run.
- An otherwise valid session file cut off anywhere before its seal line is complete, by a crash or a kill, reads as `incomplete` with every whole event before the cut; tests kill the recorder at 200 random points and cut a sealed file at every byte.
- `flow sessions` lists recorded sessions newest first, filtered by `--status`, `--user` or `--since`, from a SQLite index at `$FLOW_HOME/sessions/index.sqlite` that it refreshes from the session files; `flow index rebuild` builds it from nothing.
- `replay` (`flowd.replay.loop`) replays an eligible chain on a candidate model or system prompt with recorded tool results only, served by occurrence and linked to the candidate's own `tool_use` ids, and reports it `matched`, `diverged` (with the call that had no recorded result, or else the first call that differs) or `stopped`.
- `flow view` serves a read-only page of recorded sessions on 127.0.0.1 with a random port and token: each session's chains with their status and reason, every round's answer, and each tool call with its arguments and linked result.
- `flow view` shows each session's and chain's cost as estimated, with the price table's version and SHA-256 (`--prices FILE`, else `$FLOW_HOME/prices.json`), or as unknown with the reason; never as zero.
- `flowd.replay` reaches nothing but the model: no module it loads imports a process, socket, HTTP or MCP library, and `AnthropicModel` (extra `replay`) is the one place the model SDK is imported, with the SDK's own retries off.
- `Budget` (`flowd.replay.caps`) caps a check's model calls (every attempt counted), `max_tokens` per call, and an estimated input-token count per call taken on the assembled request; a cap hit or a missing count stops the replay as `capped`, so the check is inconclusive.
- `flow replay <sessions> (--model M | --system-prompt FILE) --caps FILE` replays every eligible chain three times in each of three sets (current A, current B, the candidate) on recorded tool results only, and reports per set how many sessions were `stable`, `mixed`, `diverged` or `stopped`; a cap hit makes the check inconclusive.
- `scripts/replay_done_when.py` records synthetic sessions on one model and replays them on it and a second one, with a cap-stop run; `--fake` runs it offline.
- `flow check` runs the three replay sets and decides `passed`, `failed` or `inconclusive` on the sessions completed in all three: regressions from current A to the candidate against the allowance from A to B, failing only above both the allowance plus 3 and 1.5 times it; under 90% coverage or any cap stop is inconclusive. It writes JSON and Markdown reports of counts and reason codes only, with the tested commit, and exits 0 only on `passed`.
- `flow agent on claude --mcp` also starts this folder's stdio MCP servers (user, local and project scope) behind the proxy, through `claude mcp remove` and `claude mcp add-json`; a project server gets a local entry, so `.mcp.json` is never written, and `flow agent off claude` puts each entry back only if it is unchanged.
- `actions/release-gate/` is a composite action and a `pull_request_target` workflow template for the release gate: it reads the candidate (`flow/candidate.toml` and its one system prompt) at the pull request's head commit through the contents API, never checks out or runs the pull request, and posts `flow/release-gate` on that commit with a GitHub App's installation token; success only when the verdict is `passed`.
- `examples/release-gate/` is a sample repository layout for the release gate: 20 synthetic sealed sessions, a prompt and a worse one, caps, the workflow, the GitHub App's settings (`flow-release-gate.app.yml`) and setup notes for the app, the protected environment and branch protection.
- `python -m flowd.contrib.mcp --host MODULE:CLASS` serves over stdio; `--ir PATH` serves recorded runs only.
- `mcp_tools` (`flowd.contrib.mcp_tools`, extra `mcp`) serves a flow's tools from MCP servers; a `deterministic` tool binds only to a remote tool marked `readOnlyHint: true`.
- Execution ids and suspension tokens from an MCP client are refused unless they match the runtime's own formats.
- `flowd._flowd` is built once per checkout: each Python build removes the other build's file, and the test suite refuses to start with two.
- The TypeScript binding covers running, resuming, replay, reading traces, redactors, the Claude provider and the serving helpers; `src/index.ts` is the export list. It has no MCP server.
- `flowd-codegen` prints a typed TypeScript contract from an IR: an interface per type, a `<Name>Tools` interface and a `<Name>` class.
- TypeScript tools are synchronous; a tool that returns a `Promise` fails with `FlowdError`.
- `pwngh-flow` is the Python binding's distribution on PyPI (the import stays `flowd`), with `cp312-abi3` wheels for Linux x86_64 and macOS arm64 and a source distribution that compiles the runtime's C sources.
- The Linux wheel is a manylinux wheel with OpenSSL's libcrypto inside; the macOS wheel loads Homebrew's `openssl@3` and `curl`. The release notes name the oldest glibc and macOS each wheel runs on.
- `flow-<version>-<os>-<arch>.tar.gz` holds `flowc`, `flowd`, `libflowd.a`, `flowd.h` and the man pages; a release attaches one for Linux x86_64 and one for macOS arm64.
- `flowd-<version>.tgz`, attached to a release, is the TypeScript binding packed for npm; it installs outside a checkout with `FLOWD_PREFIX` and is not published to npm.
- `vscode-flow` adds syntax highlighting for `.flow` files and a `flowc` problem matcher; `install.sh --errors` writes a compile task into a workspace.
- `web/` is a playground that compiles and runs Flow in the browser with WebAssembly builds of `flowc` and `flowd`; tools are stubs, as in `flowd run`.
- The playground's examples menu is built from `examples/` by `web/build.sh`; each example runs on the `--input` in its header comment.
- On the paths CI exercises, the playground sends an API key only to `api.anthropic.com` and writes it to no browser storage or URL (`web/check_keys.js`, `web/browser_check.mjs`).
- Without a key, the playground answers a `model()` call from `examples/recorded/<example>.json` when the tool, model id, output type and arguments match, and labels the answer recorded or synthetic; `scripts/record_examples.mjs` records real answers with a maintainer's key.
- The playground shows each run's token usage and an estimated cost from a sample price table, summed before one half-even rounding by `@pwngh/money` 0.3.0 (`web/vendor/money.js`, pinned by SHA-256 in `web/vendor/PIN`).
- The playground opens `flow-session(5)` files and a synthetic HR, Jira and Slack sample: it checks the seal and shows each chain's status, model turns and tool calls (`web/lib/session.js`, checked against Python on `conformance/sessions/hr-assistant.expected.json`).
- The playground's session viewer labels each tool call `read`, `change` or `unknown` with its source, using Python's `label_rules.json` and checked against `conformance/labels/` (`web/lib/labels.js`).
- The playground previews the release check's report for a synthetic check, filled from `flow check`'s own template (`web/lib/report.js`, checked against `conformance/report/sample.md`).

### Documentation

- `doc/measurements/m4.md` holds milestone 4's checks and the steps for the run on a real sample repository, the fork test included.
- `doc/measurements/m1.md` holds milestone 1's measurements and the steps for the Claude Code capture run.
- `doc/measurements/m3.md` holds milestone 3's offline run and the steps for the run on real models.
- Manual pages for the two commands, the C API, the language, the IR and the trace format are under `doc/`.
- `doc/guides/troubleshooting.md` covers build, compile and run errors.
- `doc/guides/` also holds the building, using and reproducibility guides; the README says what Flow is for and what it will not do.
- `examples/README.md` walks through five programs, from a flow with no tools to a loan decision and a human approval gate.
- `doc/guides/releasing.md` says how a tag becomes a GitHub release and a PyPI upload.
- `CONTRIBUTING.md` says how to build, test and send a change; `SECURITY.md` says how to report a problem privately.
