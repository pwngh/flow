# Using flowc, flowd and libflowd

Use the Flow language when a host application needs a typed workflow. The compiler
checks the program and writes its intermediate representation (IR) as JSON.
The C99 runtime executes the IR and records a trace. For PR receipts, the proof
runner reads the check commands from `.flow/prove.json`. It runs those commands
without compiling a Flow program. [PR receipt guide](proof-gate.md)

## Compile and run a workflow

Run these commands from a source checkout. The build needs a C compiler, Flex,
Bison, libcurl and OpenSSL libcrypto. [Build instructions](building.md)

```sh
./build.sh --no-test
flow_demo=$(mktemp -d)
flowc/flowc examples/hello.flow -o "$flow_demo/hello.ir.json"
flowd/flowd run "$flow_demo/hello.ir.json" --input 16 --trace-dir "$flow_demo/original"
```

The program doubles its input and adds ten. The command prints `42` and writes
a trace under `$flow_demo/original/hello/<execution_id>/`. Use `--flow NAME`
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
For each declared tool, the command supplies a stub that returns a default value
of the declared type. The `hello` program calls no tools. The onboarding example
declares a deterministic credit lookup, a model-backed risk assessment and a
mutation that notifies an applicant. Its real tool behavior comes from the host
callbacks. [Onboarding source](../../examples/onboarding.flow) · [Runnable examples](../../examples/README.md)

## Connect real tools and models

A C host loads the IR with `flowd_load_ir`, registers its callbacks with
`flowd_register_tool` or `flowd_register_model`, then calls `flowd_run`.
It can also register a provider through `flowd_register_provider`. The runtime
checks a supplied callback signature against the IR at registration and rejects
a mismatch with `R153`. The Python and TypeScript hosts use the same C API.
[C API](../../flowd/src/flowd.h) · [Python example](../../bindings/python/examples/README.md) · [TypeScript example](../../bindings/typescript/examples/README.md)

Both bindings include an Anthropic provider. To use it, configure
`ANTHROPIC_API_KEY` in the host and register the provider for the compiled IR.
Other providers can register through the host API. The Python binding can also
expose a workflow as an MCP tool or call tools from MCP servers. [Python provider and MCP setup](../../bindings/python/README.md) · [TypeScript provider setup](../../bindings/typescript/README.md)

## Inspect and replay a trace

Use the same shell and `flow_demo` directory as the first example.

```sh
flowd/flowd trace "$flow_demo"/original/hello/*
flowd/flowd rerun "$flow_demo/hello.ir.json" "$flow_demo"/original/hello/* --trace-dir "$flow_demo/replayed"
flowd/flowd diff "$flow_demo"/original/hello/* "$flow_demo"/replayed/hello/*
```

The trace shows the input `16` and output `42`. The rerun also prints `42`,
and the diff reports zero divergences. Each trace names its flow and execution
ID and records step inputs, outputs and any reported model usage.
`flowd_last_execution_id` returns the ID to a host. For byte-for-byte comparisons,
pin the clock and execution ID suffix and supply the same inputs and tool results.
[Trace format](../man5/flow-trace.5) · [Reproducibility](reproducibility.md)

| Command | What it does |
|---|---|
| `flowd trace DIR [--json]` | Shows the manifest and per-step records. |
| `flowd rerun IR DIR [--model ID]` | Replays a run into a new trace. By default it restores recorded tool results, including model answers. With a replacement model it invokes model steps on the recorded inputs. Mutations use their recorded results. |
| `flowd eval IR ROOT [--model ID]` | Reruns completed traces for the flows in the IR and reports which steps changed. |
| `flowd diff A B` | Compares two existing traces and reports per-node differences. |
| `flowd replay A B` | Strictly compares two existing traces and exits 1 on divergence. |

For `rerun` and `eval`, the standalone CLI supports replacement `claude-*`
models through its built-in Anthropic adapter. Set `ANTHROPIC_API_KEY` for that run. Applications using the C or
binding APIs can register other providers. The separate session recorder
replays conversations and their recorded tool results. [Session recording and replay](sessions.md)

## Approval, limits and concurrency

- A host can pause at an approval step and resume with an opaque single-use
  token. A resume can execute subsequent steps, including mutations. After a
  process crash, the runtime cannot determine whether an interrupted external
  operation took effect. [Suspension and resumption](../man7/flow-suspension.7)
- `flowd_set_budget` limits tokens, cost and time spent in model calls. After
  each call the runtime accounts for its usage. A total above its limit stops
  the run with `R161`. That call has already run. Token and cost limits rely on
  metrics from the provider.
- Serialize runtime API calls across threads. Use separate processes for
  concurrent runs. [C API threading contract](../../flowd/src/flowd.h)

The browser playground runs the compiler and runtime through WebAssembly.
The VS Code extension provides highlighting and build tasks for `.flow` files.
[Playground](https://pwngh.github.io/flow/) · [VS Code extension](../../vscode-flow/README.md)
