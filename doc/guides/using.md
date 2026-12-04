# Using flowc, flowd and libflowd

Write a typed workflow in a `.flow` file. The compiler checks the program and
writes its intermediate representation (IR) as JSON. The C99 runtime executes
the IR and records a trace. For PR receipts, Flow runs the checks listed in
`.flow/prove.json` directly. [PR receipt guide](proof-gate.md)

## Compile and run a workflow

Run these commands from a source checkout. The build needs a C compiler, Flex,
Bison, libcurl and OpenSSL libcrypto. [Build instructions](building.md)

```sh
./build.sh --no-test
flow_demo=$(mktemp -d)
flowc/flowc examples/hello.flow -o "$flow_demo/hello.ir.json"
flowd/flowd run "$flow_demo/hello.ir.json" --input 16 --trace-dir "$flow_demo/original"
```

The program doubles its input and adds ten. With input `16`, `flowd run` prints
`42` and writes a trace under `$flow_demo/original/hello/<execution_id>/`. Use `--flow NAME`
to choose a flow in a program that defines several. [Source for hello](../../examples/hello.flow)

```mermaid
flowchart LR
  A[".flow program"] --> B["flowc"]
  B --> C["JSON IR"]
  C --> D["libflowd and host callbacks"]
  D --> E["Execution trace"]
  E --> F["Rerun and compare"]
```

`flowd run` executes the program's expressions, branches and pattern matches.
For each declared tool, it supplies a stub that returns the type's default value.
The `hello` program calls no tools. The onboarding example declares a
deterministic credit lookup, a model-backed risk assessment and a mutation
that notifies an applicant. To run those tools, register their callbacks in a host
application. [Onboarding source](../../examples/onboarding.flow) · [Runnable examples](../../examples/README.md)

## Connect real tools and models

A C host loads the IR with `flowd_load_ir`, registers callbacks with
`flowd_register_tool` or `flowd_register_model`, then calls `flowd_run`.
Use `flowd_register_provider` to register a provider. If you supply a callback
signature, the runtime checks it against the IR at registration and rejects
a mismatch with `R153`. The Python and TypeScript bindings use the same C API.
[C API](../../flowd/src/flowd.h) · [Python example](../../bindings/python/examples/README.md) · [TypeScript example](../../bindings/typescript/examples/README.md)

Both bindings include an Anthropic provider. Set
`ANTHROPIC_API_KEY` in the host and register the provider for the compiled IR.
Use the host API to register other providers. The Python binding can also
expose a workflow as an MCP tool or call tools from MCP servers. [Python provider and MCP setup](../../bindings/python/README.md) · [TypeScript provider setup](../../bindings/typescript/README.md)

## Inspect and replay a trace

Use the same shell and `flow_demo` directory as the first example.

```sh
flowd/flowd trace "$flow_demo"/original/hello/*
flowd/flowd rerun "$flow_demo/hello.ir.json" "$flow_demo"/original/hello/* --trace-dir "$flow_demo/replayed"
flowd/flowd diff "$flow_demo"/original/hello/* "$flow_demo"/replayed/hello/*
```

The trace shows input `16` and output `42`. The rerun prints `42`, and the diff
reports zero divergences. Each trace records the flow name, execution ID, step
inputs and outputs, and any usage the model provider reports.
`flowd_last_execution_id` returns the ID to a host. For byte-for-byte comparisons,
pin the clock and execution ID suffix and supply the same inputs and tool results.
[Trace format](../man5/flow-trace.5) · [Reproducibility](reproducibility.md)

| Command | What it does |
|---|---|
| `flowd trace DIR [--json]` | Shows the manifest and per-step records. |
| `flowd rerun IR DIR [--model ID]` | Runs the workflow again and writes a new trace. It reuses recorded tool results, including model answers. With `--model`, it calls the replacement model with the recorded inputs. It still reuses the recorded results for mutations. |
| `flowd eval IR ROOT [--model ID]` | Reruns completed traces for the flows in the IR and reports which steps changed. |
| `flowd diff A B` | Compares two existing traces and reports per-node differences. |
| `flowd replay A B` | Checks the same trace fields as `diff` and exits 1 if any differ. |

To try a different `claude-*` model with `rerun` or `eval`, set
`ANTHROPIC_API_KEY` for the CLI's Anthropic adapter. A host application can
register other providers through the C API or its bindings. To replay a
conversation with recorded tool results, use the session CLI.
[Session recording and replay](sessions.md)

## Approval, limits and concurrency

- A host can pause at an approval step and resume with an opaque single-use
  token. Later steps can still run mutations. After a process crash, the
  runtime cannot determine whether an interrupted external operation took
  effect. [Suspension and resumption](../man7/flow-suspension.7)
- `flowd_set_budget` sets limits on tokens, cost and time spent in model calls.
  The runtime checks the totals after each call finishes and stops the run
  with `R161` if a total exceeds its limit. Token and cost totals depend on the
  metrics the provider reports.
- Serialize runtime API calls across threads. Use separate processes for
  concurrent runs. [C API threading contract](../../flowd/src/flowd.h)

The browser playground runs the compiler and runtime through WebAssembly.
The VS Code extension provides highlighting and build tasks for `.flow` files.
[Playground](https://pwngh.github.io/flow/) · [VS Code extension](../../vscode-flow/README.md)
