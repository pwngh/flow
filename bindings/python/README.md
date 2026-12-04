# flowd (Python)

Run Flow programs from Python. `flowc` compiles a `.flow` to a JSON IR; this
binding loads that IR, lets you write the leaf tools in Python, runs the flow,
and records a provenance trace of every step — which you can then replay against
a different model and diff. A thin `cffi` wrapper that static-links `libflowd`.
**Status: working.**

## The whole idea, in one flow

Here is `onboarding.flow` — a loan decision that touches all three effect levels
(a deterministic lookup, a model judgment, a side effect):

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

`load_ir` reads the compiled IR and hands you back an abstract class with **one
method per tool**. You implement the leaves; the flow's wiring runs in the
engine. Miss a method and `abc` refuses to instantiate.

```python
from flowd import load_ir, Runtime

Onboard = load_ir("onboarding.ir.json")

class Host(Onboard):
    def fetch_credit(self, id):                       # deterministic
        return BUREAU.get(id, {"score": 600, "history_years": 0})

    def assess_risk(self, report, amount):            # model (heuristic fallback)
        band = "LOW" if report["score"] >= 720 else "MEDIUM" if report["score"] >= 640 else "HIGH"
        return {"approve": report["score"] >= 640, "band": band, "rationale": "..."}

    def notify_applicant(self, email, band):          # mutation
        send_email(email, f"risk band: {band}")
        return True

with Runtime(Host(), trace_dir="traces") as rt:
    decision = rt.run({"id": "cust_42", "email": "alice@example.com", "amount": 15000})
    # -> {"approve": True, "band": "LOW", "rationale": "..."}
```

`examples/onboarding.py` is the full runnable version. `python onboarding.py`.

## What it recorded

That `run` wrote `traces/onboard/<exec>/`. Every node captures the exact inputs
and output of a step, so a reader can reconstruct *why* the decision came out the
way it did. The model step:

```json
// traces/onboard/<exec>/nodes/n2.json
{
  "node_kind": "model_call",
  "model": "claude-underwriter-v1",
  "invocations": [{
    "inputs": { "report": { "score": 760, "history_years": 9 }, "amount": 15000 },
    "output": { "inline": { "approve": true, "band": "LOW", "rationale": "..." } }
  }]
}
```

The manifest alongside it carries `ir_hash` / `input_hash` / `output_hash`,
status, and a token/cost budget. Read the JSON directly, or `open_trace(dir)`
for a `Trace` with `.input`, `.output`, `.status`, `.budget`, `.model_calls`,
and `.nodes`. After a `run`, `resume` or `replay`, `rt.last_execution_id` names
the record that call wrote: `<trace_dir>/<flow>/<execution_id>`.

## Serve the `model()` tools with Claude — no adapter code

The source install below includes the Anthropic SDK through the `replay` extra. For the provider alone, use the `anthropic` extra. [Install and test](#install--test)

The `assess_risk` heuristic above is a fallback. Register the bundled provider
and the same flow runs that step against Claude — which derives its
structured-output schema *from the IR's declared `RiskDecision` type*, so it
can't hand back a malformed value, and reports tokens/cost into the trace:

```python
from flowd import secret_redactor
from flowd.contrib.anthropic import anthropic_provider

rt.set_redactor(secret_redactor())                       # keep key-shaped bytes out of traces
rt.register_provider(anthropic_provider("onboarding.ir.json"))
```

Two lines, no `async` plumbing. The credential lives in the provider (the SDK
reads `ANTHROPIC_API_KEY` from the environment), never in flow inputs.
`json_schema_for(ir, type)` exposes the schema derivation on its own.

Cap what a run may spend:

```python
rt.set_budget(tokens=50_000, cost_cents=200)
```

When a model call pushes a run's total past a limit, the run stops at that call
and raises `FlowdError` with code `R161`. No later step runs, and `try ... else`
does not catch it. The trace keeps that call's usage. Tokens and cost are
counted from providers that report them, like the one above, and time is
measured for every provider call; a model method on your class counts toward
none of them.

## Replay a past decision against a new model, and diff

This is the reason for recording everything: re-run a decision against a
different model, with the inputs captured the first time, and see what moved.

```python
from flowd import Runtime, diff_traces

rt = Runtime.open("onboarding.ir.json")                  # tool-less: replay + inspect only
rt.register_provider(anthropic_provider("onboarding.ir.json"))
rt.replay("traces/onboard/<exec>", "replays", model="claude-opus-4-8")

print(diff_traces("traces/onboard/<exec>", "replays/onboard/<exec>").summary())
# -> which nodes changed, old -> new
```

`replay(orig, new, model=None)` restores every node from the trace when `model`
is `None` (a `mutation` is never re-invoked); a model id re-invokes only the
model nodes, with the recorded inputs.

## Human-in-the-loop: suspend and resume

A suspending tool makes `run` return a `Suspension` instead of a value. Hand the
decision back once the wait is satisfied:

```python
out = rt.run(applicant)
if isinstance(out, Suspension):
    out = rt.resume(out.token, {"approver": "ops", "decision": "approve", ...})
```

The token is an opaque id, not a path: store it and hand it back as it is. Any
`Runtime` on the same IR and `trace_dir` can resume it, once; a second resume
raises `FlowdError` with code `R159`.

Resume is a *separate* execution: it writes a new trace linked via `resumed_from`
while the suspended trace stays `suspended`, untouched. Steps before the gate
are restored from that trace, so a mutation is not repeated; steps after it run
live. v1 ships one suspending tool, the built-in `await_human_approval`.

## Serving in production

A Flow run is atomic, so the production model is small: **one Runtime per unit of
work, at-least-once delivery, idempotent mutations, suspend/resume for waits.**
`flowd.serve` makes that plumbing first-class — pluggable `Store`s, an
`@idempotent` wrapper so a re-run can't double-fire a mutation, and `Pending` to
park and resume suspensions across processes:

```python
from flowd import Runtime, Suspension
from flowd.serve import FileStore, idempotent, Pending

idem    = FileStore("state/idem")            # any Store: MemoryStore, FileStore, or your own over Redis/Dynamo
pending = Pending(FileStore("state/pending"))

class Host(Onboard):
    @idempotent(idem)                        # claims the key atomically — an at-least-once retry can't re-send
    def notify_applicant(self, email, band):
        send_email(email, f"risk band: {band}"); return True

def handle(application):                     # request or worker: run, and park if it pauses for a human
    with Runtime(Host(), trace_dir="traces") as rt:
        out = rt.run(application)
        if isinstance(out, Suspension):
            pending.park(out.token, context={"id": application["id"]})
            return {"status": "pending", "token": out.token}    # safe to exit; the token is durable
        return out

def on_approval(token, decision):            # webhook, a different process: resume on the same IR
    with Runtime(Host(), trace_dir="traces") as rt:
        return pending.resume(rt, token, decision)              # the final value, or re-parks if it suspends again
```

`examples/serving/` has runnable references for the common shapes — request/response
(`request_response.py`), a job worker (`worker.py`), and a webhook that resumes a
suspended run (`webhook_resume.py`) — plus the operational model and its limits
(it is not durable execution; see `examples/serving/README.md`).

## Serve a flow to MCP clients

`flowd.contrib.mcp` turns a Flow program into a Model Context Protocol server.
Every flow becomes one tool, and nothing about the tool is written by hand: the
input schema comes from the flow's declared input type, the output schema from
its output type, and `readOnlyHint` from the effect levels of the tools the flow
reaches. A flow that can reach a `mutation` is advertised as a write, including
through a subflow. Every other flow is advertised as read-only. Install the Python binding with its `mcp` extra first. [Install and test](#install--test)

```sh
python -m flowd.contrib.mcp --host onboarding:OnboardImpl    # over stdio
```

or build the server yourself and mount it on any transport the SDK supports:

```python
from flowd import Runtime
from flowd.contrib.mcp import mcp_server

rt = Runtime(Host(), trace_dir="traces")
server = mcp_server(rt)                # an mcp.server.Server
```

What a client sees for `onboarding.flow`, and what one call returns:

```
onboard       readOnlyHint=false   {id: string, email: string, amount: integer}
              "Tools it calls: fetch_credit (deterministic),
               assess_risk (model claude-underwriter-v1), notify_applicant (mutation)."
flow_trace    readOnlyHint=true    the recorded inputs and output of every step
flow_replay   readOnlyHint=true    re-execute a record; a mutation is never invoked again
flow_resume   readOnlyHint=false   hand a decision to a suspended run

onboard({"id": "cust_42", "email": "alice@example.com", "amount": 15000})
-> {"status": "complete", "execution_id": "exec_2026_12_02_8c74f6",
    "output": {"approve": true, "band": "LOW", "rationale": "..."}}
```

Each call is an ordinary Flow run, so it writes a trace, and the client can read
that record back with the `execution_id`: `flow_trace` returns what each step
received and produced, and `flow_replay` re-executes the run and reports which
steps changed (pass `model` to re-run only the model steps against another
model). A flow that suspends returns `{"status": "suspended", "token": ...}`;
`flow_resume` hands it the decision.

Details worth knowing:

- **Argument shape.** A flow with named parameters takes one argument per
  parameter. A flow with the implicit `it` takes the arguments as that record,
  or a single `input` property when `it` is not a record.
- **Errors.** A type error or a failed tool is a tool result with `isError`,
  carrying the runtime's diagnostic; the server keeps serving. Only an unknown
  tool name is a protocol error.
- **Ids and tokens are checked.** An execution id names a directory, so one
  that does not match the runtime's format is refused before it is used to
  build a path. A suspension token is the runtime's own opaque id
  (`flow/execution/id`): the runtime checks it, resolves it under its trace
  directory and never opens a path a client sends. A token resumes once.
- **One call at a time.** `libflowd` is non-reentrant per handle; concurrent
  calls are serialized, and the C runtime runs on a worker thread, off the
  event loop. Use one server per `Runtime`, and keep host state that is bound
  to a thread out of the tools.
- **The runtime names the record.** `execution_id` is the runtime's own answer
  (`Runtime.last_execution_id`), so it is right even when another process
  writes to the same trace directory during the call.
- **Printing is safe.** Over stdio, a host that prints, at import or inside a
  tool, goes to stderr and cannot corrupt the protocol stream.
- **`--ir PATH` without a host** serves recorded runs only: `flow_trace` and
  `flow_replay`, no flow tools.

## Use MCP servers as a flow's tools

`flowd.contrib.mcp_tools` is the other direction: the tools a flow declares
are served *by* MCP servers. Flow becomes the typed, recorded layer over tools
it does not own. Map each Flow tool to a server and the tool's name there, and
pass the host you get back to `Runtime`:

```python
from flowd import Runtime
from flowd.contrib.mcp_tools import mcp_tools

host = mcp_tools("onboarding.ir.json", {
    "fetch_credit":     (bureau, "lookup_credit"),
    "notify_applicant": (mailer, "send_email"),
}, local=Underwriter())               # serves assess_risk in Python

with host, Runtime(host, trace_dir="traces") as rt:
    decision = rt.run({"id": "cust_42", "email": "alice@example.com", "amount": 15000})
```

`bureau` and `mailer` are anything `mcp.Client` accepts: a URL, a
`StdioServerParameters`, a transport, or a server object in the same process.
Each remote result is checked against the Flow tool's declared output type and
written to the trace like any other step. Replay restores it from that record,
so a remote `mutation` is never called a second time.

The bindings are checked when the host is built, before any flow runs:

- **Every Flow tool is served.** Each one is bound to a remote tool or is a
  method on `local`. A binding for a tool the flow does not declare is refused.
- **The remote tool exists and fits.** It must be in the server's listing, and
  every argument it requires must be a parameter of the Flow tool. Arguments
  are passed by parameter name.
- **A `deterministic` tool needs a read-only remote.** If the remote tool does
  not say `readOnlyHint: true`, the binding is refused. Declare the Flow tool
  `effect mutation`, or bind it with
  `Remote(server, "tool", assume_read_only=True)` when you know it only reads.

Details worth knowing:

- **Errors.** A remote result with `isError` raises `McpToolError` inside the
  tool, so the run fails and the trace records the message on that step. A
  protocol error or a timeout does the same.
- **Results.** The remote tool's structured content is the value. A server
  wraps a scalar or a list as `{"result": value}`; that is unwrapped when the
  Flow type is not a record. A text-only result is the text itself for a
  `string` tool, and is read as JSON for any other type.
- **One background thread.** Flow tool callbacks are synchronous and the MCP
  client is async, so the host runs one event loop on its own thread. Bindings
  to the same server share one connection. Close the host, or use it as a
  context manager, to disconnect and stop the thread.
- **`timeout`** is how long to wait for each reply from a server (default 60
  seconds).

## Install & test

Install the binding from this source checkout in a Python virtual environment.
The distribution name is `pwngh-flow`. Import it as `flowd`.

```sh
CFLAGS=-fPIC ./build.sh --no-test       # build the native libraries in a fresh checkout
python -m pip install -e 'bindings/python[test,mcp,gateway,replay]'
python -I -c "import flowd"
python -I -m flowd --version
(cd bindings/python && python -m pytest)
```

The Python package installs the session CLI as `flow`. Use `python -I -m flowd` to
select it explicitly. The native runtime executable is `flowd`. For PR receipts
from any directory, use the [proof CLI](../../README.md#verify-a-pull-request).
The release workflow builds wheels for Linux x86_64 and macOS arm64.
See the [release guide](../../doc/guides/releasing.md) for wheel requirements
and the publishing process.

Needs Python 3.10+, a C compiler, and `libflowd.a`. libcrypto + libcurl must be
linkable (macOS defaults to Homebrew `openssl@3` / `curl`; override with
`FLOWD_OPENSSL_LIBDIR` / `FLOWD_CURL_LIBDIR`). This is cffi API/static mode, so
`cffi 1.16+` is both a build and a runtime dependency.

A checkout holds one built extension. `pip install -e .` writes
`flowd/_flowd.abi3.so` and `python -m flowd._cffi_build` writes an
interpreter-tagged `flowd/_flowd.*.so`, which Python would import first. Each
build removes the other's file, and the test suite refuses to start if it
finds more than one.

## Notes & caveats

- **Signatures are checked at registration.** `abc` enforces that every tool
  method exists. `Runtime` then tells `libflowd` what each method takes and
  returns, and `libflowd` compares that with the IR: a method that lacks an IR
  parameter, misnames one, or requires one the IR never passes raises
  `FlowdRegistrationError` (`R153`) when the `Runtime` is built, not mid-run.
  Parameters or returns annotated `str`, `int`, `float`, `bool` or a `list` of
  those are checked against the IR's types too; other annotations and
  unannotated parameters are not. Parameters with defaults and `**kwargs` are
  fine. Effect levels come from the IR, not the method bodies.
- **`impl_version`** (set on the class or via `Runtime(..., impl_version=...)`)
  is threaded through registration, but the current `libflowd` build does not
  yet persist it into trace artifacts.
- **Concurrency.** Serialize runtime API calls across threads, including calls on different handles. Use separate worker processes for concurrent runs. The binding keeps providers and redactors alive for the lifetime of the handle. Use the context manager to close it.
- **Selecting a flow, marshalling I/O.** `run` executes the IR's first flow;
  `run(input, flow="name")` selects another. A bare implicit `it` scalar takes a
  scalar (`run(16)`), a record takes a dict, a multi-parameter flow a dict keyed
  by parameter name.

## Layout

```
flowd/
  __init__.py            load_ir, Runtime, Suspension, FlowdError, secret_redactor
  trace.py               open_trace, Trace, diff_traces
  schema.py              json_schema_for (IR type -> JSON Schema)
  redactors.py           secret_redactor (built-in trace redactor)
  serve.py               idempotent, Pending, Store/MemoryStore/FileStore (production helpers)
  contrib/anthropic.py   anthropic_provider (serve model() tools via Claude)
  contrib/mcp.py         mcp_server, flow_tools (serve flows to MCP clients)
  contrib/mcp_tools.py   mcp_tools, Remote (a flow's tools served by MCP servers)
examples/                onboarding.py — a runnable host
  serving/               request/response, worker, webhook — runnable references
tests/                   pytest suite + compiled fixture IRs
```
