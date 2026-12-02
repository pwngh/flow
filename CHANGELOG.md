# Changelog

## Unreleased

### Added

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
- A trace is byte-identical for the same IR, input and tool results when `SOURCE_DATE_EPOCH` and `FLOWD_EXECUTION_ID_SUFFIX` are set to the same values (`audit.log` excepted).
- `flowd_replay` re-executes a recorded run into a new trace; with a model id it invokes only the model calls again, on the recorded inputs. A `mutation` is never invoked again.
- `flowd diff <a> <b>` reports the per-node differences between two traces as JSON; `flowd replay <a> <b>` strictly compares two existing traces, without running the flow, and exits 1 on any difference.
- `flowd_run` returns a suspension token when a flow reaches `await_human_approval`; `flowd_resume` continues it in a new trace linked by `resumed_from`, and the suspended trace is unchanged.
- `flowd_register_provider` routes model calls to a provider adapter; the gateway applies the tool's `retry` clause and caches repeated requests in memory.
- `flowd_set_budget` sets token, cost and elapsed-time limits for a run, checked at each model call (`R161` past a limit); `flowd_cancel` stops a run at the next binding (`R160`).
- `flowd_set_redactor` passes tool inputs and outputs and the flow's input and output through a host callback before they are written to a trace.
- `anthropic_adapter` (`flowd/src/adapters/anthropic.h`) serves model ids that start with `claude-` through the Messages API.
- `load_ir` in the Python binding returns an abstract class with one method per tool; `Runtime` runs the flow with an instance of it.
- `Runtime.run` returns the output or a `Suspension`; `Runtime.resume` hands a decision to a suspended run.
- `Runtime.replay` re-executes a recorded run (`model=` names another model); `diff_traces` reports the nodes that changed, and `open_trace` reads one trace.
- `secret_redactor` replaces known credential shapes with `[REDACTED]` before a trace is written (`Runtime.set_redactor`).
- `anthropic_provider` (`flowd.contrib.anthropic`, extra `anthropic`) serves every `model` tool with Claude; the output schema comes from the tool's declared type, and token counts go into the trace.
- `idempotent` (`flowd.serve`) wraps a tool; a repeated call with the same key returns the first result without calling it again.
- `Pending` (`flowd.serve`) parks a suspension token in a `Store` and resumes it from another process; `MemoryStore` and `FileStore` implement `Store`.
- `mcp_server` (`flowd.contrib.mcp`, extra `mcp`) serves each flow as one MCP tool; the schemas come from the flow's types, and `readOnlyHint` is false for a flow that can reach a `mutation`.
- `flow_trace`, `flow_replay` and `flow_resume` are MCP tools that read a recorded run, re-execute it, and resume a suspended one.
- `python -m flowd.contrib.mcp --host MODULE:CLASS` serves over stdio; `--ir PATH` serves recorded runs only.
- Execution ids and suspension tokens from an MCP client are refused unless they match the runtime's own formats.
- The TypeScript binding covers running, resuming, replay, reading traces, redactors, the Claude provider and the serving helpers; `src/index.ts` is the export list. It has no MCP server.
- `flowd-codegen` prints a typed TypeScript contract from an IR: an interface per type, a `<Name>Tools` interface and a `<Name>` class.
- TypeScript tools are synchronous; a tool that returns a `Promise` fails with `FlowdError`.
- `vscode-flow` adds syntax highlighting for `.flow` files and a `flowc` problem matcher; `install.sh --errors` writes a compile task into a workspace.
- `web/` is a playground that compiles and runs Flow in the browser with WebAssembly builds of `flowc` and `flowd`; tools are stubs, as in `flowd run`.

### Documentation

- Manual pages for the two commands, the C API, the language, the IR and the trace format are under `doc/`.
- `doc/guides/troubleshooting.md` covers build, compile and run errors.
