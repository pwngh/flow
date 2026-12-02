# Examples

Flow programs, smallest first. The playground's examples menu is built from
these files. Each file opens with comments that
explain it. Build the tools once from the repo root, then run every command
below from the repo root too.

```sh
./build.sh --no-test
```

`flowc` compiles a `.flow` file to a JSON IR. `flowd run` executes the IR and
writes a trace. It registers a **stub** for every declared tool (a default
value of the right type), so all three examples run with no host code.

## 1. hello: a flow with no tools

[`hello.flow`](hello.flow) doubles its input and adds ten. Nothing is
stubbed, so the answer is real.

```sh
flowc/flowc examples/hello.flow -o /tmp/hello.ir.json
flowd/flowd run /tmp/hello.ir.json --input 16     # -> 42
```

## 2. triage: a type, a tool, a branch

[`triage.flow`](triage.flow) declares a record type and a model-backed tool,
calls the tool, then picks a tier with `if/else`. The tool is stubbed. The
branch runs for real.

```sh
flowc/flowc examples/triage.flow -o /tmp/triage.ir.json
flowd/flowd run /tmp/triage.ir.json --input 750   # -> 2
```

## 3. onboarding: three effect levels

[`onboarding.flow`](onboarding.flow) is a loan decision. Each of its tools
declares a different effect level, and that level decides how the runtime
records and replays the step.

| Tool | Effect | Meaning |
|------|--------|---------|
| `fetch_credit` | `deterministic` | a lookup with no side effects |
| `assess_risk` | `model("claude-underwriter-v1")` | an LLM judgment, recorded with its model id |
| `notify_applicant` | `mutation` | a side effect; replay restores it and never calls it again |

Compile it and run it with stub tools:

```sh
flowc/flowc examples/onboarding.flow -o /tmp/onboarding.ir.json
flowd/flowd run /tmp/onboarding.ir.json --trace-dir /tmp/traces \
  --input '{"id":"cust_42","email":"alice@example.com","amount":15000}'
# -> {"approve":false,"band":"","rationale":""}
```

The decision is empty because the stubs return default values. The trace is
still complete: one node per step, each with its effect level, inputs and
output.

```sh
cat /tmp/traces/onboard/*/manifest.json     # status, hashes, model calls
cat /tmp/traces/onboard/*/nodes/n2.json     # the model step
cat /tmp/traces/onboard/*/nodes/n3.json     # the mutation
```

The compiled IR is also checked in as
[`onboarding.ir.json`](onboarding.ir.json), so the compile step is optional:
`flowd/flowd run examples/onboarding.ir.json` works on its own.

### Run it with real tools

A host supplies the tool implementations and the runtime does the rest. Both
bindings ship a host for this same flow. Without `ANTHROPIC_API_KEY` the model
step uses a local heuristic, so both run offline and print
`{"approve": true, "band": "LOW", ...}`.

Python, in [`../bindings/python/examples`](../bindings/python/examples)
(`onboarding.py`):

```sh
(cd bindings/python && ./install.sh && python3 examples/onboarding.py)
```

TypeScript, in
[`../bindings/typescript/examples`](../bindings/typescript/examples)
(`onboarding.ts`):

```sh
(cd bindings/typescript && npm install && npm run build)
(cd bindings/typescript/examples &&
  npx tsc onboarding.ts onboarding.flow.ts --module commonjs --target es2022 \
    --moduleResolution node --esModuleInterop &&
  node onboarding.js)
```

Each binding's README shows the next steps: serving the model step with
Claude, replaying a recorded decision against another model, and diffing the
two traces.

## 4. ticket: one model answer

[`ticket.flow`](ticket.flow) sends a support ticket to a model tool and
returns its typed answer. With stubs the answer is empty.

```sh
flowc/flowc examples/ticket.flow -o /tmp/ticket.ir.json
flowd/flowd run /tmp/ticket.ir.json --input '"login keeps failing, please refund"'
```

## 5. review: a human approval gate

[`approval/review.flow`](approval/review.flow) drafts a reply with a model,
then stops at `await_human_approval` until a person decides. `flowd run`
prints a suspension token; a host resumes the run with the decision. Its
token is random by design, so it lives in its own folder, outside the
byte-identity check that runs every top-level example.

```sh
flowc/flowc examples/approval/review.flow -o /tmp/review.ir.json
flowd/flowd run /tmp/review.ir.json --input '"how do I export my data?"'
```

## Recorded answers

[`recorded/`](recorded) holds model answers for the playground, one file per
example: each `model()` call's arguments and answer. Today they are
synthetic placeholders, written by hand; `scripts/record_examples.mjs`
replaces them with answers from a real model. See `web/README.md`.

## More

For the language reference see `man doc/man5/flow.5`, and
`man doc/man7/flow-effects.7` for the effect levels. For how to link
`libflowd` from C, see [../flowd/README.md](../flowd/README.md). For larger
programs, see `../flowc/tests/corpus/`.
