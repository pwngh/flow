<div align="center">

<img src="doc/assets/mascot.svg" width="168" alt="Flow's otter, holding a strip of paper tape with a check mark on it">

# flow

**Agent workflows you can audit and replay.**

Write the workflow as a small typed program. Flow records what every step<br>
received and produced, and can run the same decision again on another model<br>
without repeating a side effect.

[![ci](https://github.com/pwngh/flow/actions/workflows/ci.yml/badge.svg)](https://github.com/pwngh/flow/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![C99](https://img.shields.io/badge/C-99-555)
![runs on Linux and macOS](https://img.shields.io/badge/runs%20on-Linux%20%7C%20macOS-8a6846)

[Quick start](#quick-start) · [How it works](#how-it-works) · [Commands](#commands) · [What it will not do](#what-it-will-not-do) · [Docs](#docs) · [Playground](https://pwngh.github.io/flow/)

</div>

<p align="center">
  <img src="doc/assets/demo.svg" width="820" alt="A terminal: hello.flow is compiled and run and prints 42, then a recorded decision is replayed on another model and the diff lists the two steps that changed">
</p>
<p align="center"><sub>Real output. The first run is <code>examples/hello.flow</code>; the replay is the <code>score</code> fixture from the Python binding's tests.</sub></p>

## What this is

Flow is a language, a compiler and a runtime in one repository:

- **The language** describes an agent workflow as typed steps. Each tool a step calls declares its effect: a lookup, a model call, or a change to the outside world.
- **`flowc`** compiles a `.flow` file into a JSON program, the IR.
- **`flowd`** runs the IR and writes a trace: the inputs, output and model of every step.

Python and TypeScript bindings wrap the same runtime, so a host writes only the tools. The Python binding can also serve any flow to MCP clients.

```flow
type Applicant    = { id: string, email: string, amount: int }
type CreditReport = { score: int, history_years: int }
type RiskDecision = { approve: bool, band: string, rationale: string }

tool fetch_credit(id: string) -> CreditReport
  effect deterministic
tool assess_risk(report: CreditReport, amount: int) -> RiskDecision
  effect model("claude-underwriter-v1")
tool notify_applicant(email: string, band: string) -> bool
  effect mutation

flow onboard(Applicant) -> RiskDecision {
  report   = fetch_credit(it.id)
  decision = assess_risk(report, it.amount)
  sent     = notify_applicant(it.email, decision.band)
  decision
}
```

## Does it actually work?

It is a beta, and this is what stands behind it today:

- `make test` passes 72 checks in `flowc` and 43 in `flowd`.
- CI builds both under GCC and Clang with `-std=c99 -pedantic -Wall -Wextra -Werror`, then runs them under AddressSanitizer, UBSan and TSan.
- CI fuzzes the two parsers that read untrusted input, and checks that the IR and the traces come out byte for byte the same.
- The Python binding has 99 tests. They include the MCP server driven by a real MCP client, in process and over stdio. These run locally and are not in CI yet.

The limits are under [What it will not do](#what-it-will-not-do).

## Why it is different

- **Effects are declared.** Every tool says whether it is deterministic, a model call or a mutation. The compiler carries that into the IR, so the runtime knows which steps touch the outside world.
- **Every step is recorded.** A trace holds each step's inputs and output, the model that answered, token counts, and hashes of the program, the input and the result.
- **Replay never repeats a side effect.** A replay restores mutations from the record. Only the model steps run again, on the inputs they saw the first time.
- **Same input, same bytes.** The IR is byte-deterministic. Traces are byte-identical once the clock and the id suffix are pinned.
- **One runtime, several hosts.** C, Python and TypeScript all drive the same `libflowd`, and read the same IR and the same traces.
- **Plain C99.** The compiler and the runtime need a C compiler, flex, bison, libcurl and libcrypto.

## Quick start

```sh
git clone https://github.com/pwngh/flow && cd flow
./build.sh                                        # builds and tests flowc, then flowd
flowc/flowc examples/hello.flow -o /tmp/hello.ir.json
flowd/flowd run /tmp/hello.ir.json --input 16     # -> 42
```

That run also wrote a trace under `traces/hello/`. To try the language without building anything, use the [playground](https://pwngh.github.io/flow/), which compiles and runs Flow in the browser.

To run a flow with real tools, pick a binding:

- [Python](bindings/python/README.md): `load_ir`, `Runtime`, replay and diff, a Claude provider, and the MCP server.
- [TypeScript](bindings/typescript/README.md): the same runtime through N-API, with generated types.

## Works with

| | |
|---|---|
| **Systems** | Linux and macOS, on x86_64 and arm64. |
| **Hosts** | C through `libflowd`, Python 3.10 or newer, and Node through the TypeScript binding. |
| **Models** | Any model, through a provider the host registers. A Claude provider ships with both bindings. |
| **MCP** | The Python binding serves each flow as one MCP tool. See [Serve a flow to MCP clients](bindings/python/README.md#serve-a-flow-to-mcp-clients). |
| **Editors** | VS Code syntax highlighting, in `vscode-flow/`. |

## How it works

```mermaid
flowchart LR
  A[".flow source"] --> B["flowc"]
  B --> C["IR<br>(JSON)"]
  C --> D["flowd<br>+ your tools"]
  D --> E["trace"]
  E --> F["replay on<br>another model"]
  F --> G["diff"]
  E --> G
```

1. **Write** the workflow: types, tools with their effects, and flows that bind one step to the next.
2. **Compile** it with `flowc`. Type errors stop here, each with a numbered diagnostic.
3. **Run** the IR with `flowd`. The flow's own logic runs in the runtime. The tools are yours, registered by a host.
4. **Record.** Each run writes `traces/<flow>/<execution id>/` with a manifest and one file per step.
5. **Replay** a recorded run. With no model named, every step is restored and the result must match. With a model named, only the model steps run again.
6. **Diff** the two traces to see which steps changed and how.

## Commands

| Command | What it does |
|---|---|
| `flowc file.flow -o file.ir.json` | Compiles a flow to IR. |
| `flowd run file.ir.json [--flow NAME] [--input JSON] [--trace-dir DIR]` | Runs a flow with stub tools and writes a trace. |
| `flowd replay <trace_a> <trace_b>` | Compares two traces strictly and exits 1 if they differ. |
| `flowd diff <trace_a> <trace_b>` | Reports the differences step by step, as JSON. |
| `python -m flowd.contrib.mcp --host MODULE:CLASS` | Serves a flow to MCP clients over stdio. |

Running a recorded trace against another model goes through the library: `flowd_replay` in C, `Runtime.replay` in the bindings.

## What it will not do

- **Survive a crash mid-run.** A run is atomic. This is not durable execution.
- **Resume a flow that has steps after its approval gate.** Today that fails with `R155`. A flow whose gate is its last step resumes correctly.
- **Check a tool's signature.** A tool's argument and return types are not checked when the host registers it.
- **Run two flows at once on one runtime handle.** `libflowd` is non-reentrant per handle. Use one runtime per unit of work.
- **Run your tools from the command line.** `flowd run` uses stub tools. Real tools need a host.
- **Repeat a mutation on replay.** This one is by design.

## Docs

| | |
|---|---|
| [Building](doc/guides/building.md) | Toolchain, building each part by hand, and what CI runs. |
| [Using flowc, flowd and libflowd](doc/guides/using.md) | Compiling, running, replay and diff, with the C calls. |
| [Reproducibility](doc/guides/reproducibility.md) | What is byte-identical, and what has to be pinned. |
| [Troubleshooting](doc/guides/troubleshooting.md) | Build and runtime problems. |
| [examples/](examples/) | Small programs to read and run. |
| Man pages in `doc/` | `flow(7)`, `flow-effects(7)`, `flow-provenance(7)`, `flow-suspension(7)`, `flow(5)`, `flow-ir(5)`, `flow-trace(5)`, `flowc(1)`, `flowd(1)`, `libflowd(3)`. |

## Project layout

```
flowc/         # C99 compiler; ships the flowc CLI and libflowc.a
flowd/         # C99 runtime; ships the flowd CLI and libflowd.a
examples/      # small, runnable .flow programs
bindings/
  python/      # Python binding to libflowd via cffi; serves flows to MCP clients
  typescript/  # TypeScript binding to libflowd via N-API
vscode-flow/   # VS Code extension: grammar and syntax support for .flow files
web/           # WebAssembly playground: compile and run Flow in the browser
doc/           # guides and man pages
```

## License

MIT. See [LICENSE](LICENSE).
