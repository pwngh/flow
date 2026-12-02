# Flow playground (WebAssembly)

A static page that compiles and runs Flow entirely in the browser: edit a
`.flow` program, see its IR, its output, and the recorded trace. No server.

## Why it's safe to run untrusted input

`flowd run` here uses **type-directed stub tools** (`flowd/src/stub_host.c`):
the flow's own logic — bindings, pipelines, `match`, branches — executes for
real, but every leaf tool returns a default value of its declared output type.
There is no network and no side effect, so evaluating an arbitrary program is a
pure, deterministic computation. The only thing worth bounding is CPU/memory.

## Where your API key goes

The page runs offline by default. With an Anthropic key in the key field,
`model()` tools call Claude straight from the browser. CI checks two things
about that key on every change:

- `web/check_keys.js` reads the page's source. Every `fetch` must take a
  literal `https://api.anthropic.com/` URL; `XMLHttpRequest`, `WebSocket`,
  `EventSource`, `sendBeacon`, dynamic `import()`, IndexedDB, the Cache API,
  service workers, `document.cookie`, `cookieStore` and scripts or frames from
  other hosts are banned; and every line that uses the key must be one of a reviewed list: it
  is read from its field, sent as the `x-api-key` header of the one fetch, and
  tested for presence.
- `web/browser_check.mjs` loads the built page in Chromium, types a dummy key
  and runs a flow in live mode. It fails if any request goes to a host other
  than the page's own and `api.anthropic.com`, if it opens a WebSocket or
  starts a service worker, or if the key is ever written to `localStorage`,
  `sessionStorage`, a cookie or the URL (every write is recorded, and base64 is
  decoded), or is found there after the run and after a reload. Anthropic is
  not called; the check answers for it.

So, for the paths these checks cover, the key goes only to
`api.anthropic.com` and is not stored by the page. They check this page's
code, not your browser, its extensions or its password manager.

## Recorded model answers

Without a key, a `model()` tool would return an empty default, so a first run
looks like nothing happened. Each example can ship answers recorded from one
run: `examples/recorded/<example>.json`. When a call's tool, model id, output
type and arguments all match a recorded call, the page answers it from the
recording and says so under the output. Change the input or the flow and the
recording no longer matches; the tool gets its default again. Replay always
uses the tool cards, never recordings.

A recording is either `"source": "model"`, with the model and the date, or
`"source": "synthetic"`, a placeholder written by hand, which the page labels
as not from a model. The files in the repository today are synthetic. To
record real answers, build the page and run, with your own key:

```sh
web/build.sh
ANTHROPIC_API_KEY=... node scripts/record_examples.mjs   # --model, --only <example>
```

It sends the request the page sends in live mode (`web/lib/model.js`), one
per `model()` call, and rewrites the files. A model change needs a new
recording. `verify.js` checks every recording is used by its example.

## Estimated cost

Each model answer the run used carries the token counts the API reported (a
recording keeps them too). Under the output, the page shows the counts and an
estimated cost: every category's tokens times its price, summed over every
call, then divided and rounded once, half-even. A call without usage, or a
category without a price, makes the cost unknown, never zero.

The arithmetic is `@pwngh/money` 0.3.0, vendored as `web/vendor/money.js`
(built from commit `5c7d680`; `web/vendor/PIN` holds its SHA-256). The prices
are `SAMPLE_PRICES` in `web/lib/cost.js`: made-up numbers that show the
arithmetic, not Anthropic's prices. `verify.js` checks the file against its
pin, runs money's own `selfTest()`, and checks the rounding.

## Recorded session viewer

"Open the sample" shows a synthetic recorded session: an HR, Jira and Slack
assistant, in Flow's session format (`flow-session(5)`). "Open a file" reads a
session file from your disk; it stays in the page. The viewer checks the seal,
derives the chains, and shows each chain's status and reasons, every model
turn, and every tool call with its result.

`web/lib/session.js` ports Python's reader and chain rules. `verify.js` checks
that it reports what Python reports for the sample:
`conformance/sessions/hr-assistant.expected.json`, which
`scripts/make_session_sample.py` writes with Python's own reader. The hash
chain needs the key that sealed the file. The sample ships with its synthetic
key; for your own files the key stays on your machine, so the viewer checks
everything else and says the chain was not checked.

Each tool call shows a display label, `read`, `change` or `unknown`, and where
it came from: Claude Code's own tool table, a word in the tool's name, or a
word in the first sentence of its description. `web/lib/labels.js` ports
Python's labeler; the build reads the rules from Python's own
`bindings/python/flowd/session/label_rules.json`, and `verify.js` runs the
shared cases in `conformance/labels/`. A label is for reading only: it never
grants permission and never decides the release gate. Labels a person
accepted live on their machine, so the page does not have them.

## Release check preview

"Preview the sample report" shows the report `flow check` writes, for a
synthetic check of 200 sessions: three sets of three replays, counts and
reason codes only. `web/lib/report.js` ports Python's verdict and report, and
the build reads the template from `bindings/python/flowd/check/report_template.md`,
the file `report.py` fills. `verify.js` checks the sample renders exactly as
Python rendered it in `conformance/report/sample.md`.

## How it's built

Two WebAssembly modules, because flowc and flowd each define their own
`arena_`/`diag_` symbols and would collide in one link — and because the IR is
the seam between them, exactly as in the native CLI chain:

```
source ──▶ flowc.wasm (flow_compile) ──▶ IR ──▶ flowd.wasm (flow_run) ──▶ output + trace
```

`flowd.wasm` is compiled with `-DFLOWD_BUILTIN_SHA256` (the vendored SHA-256 in
`flowd/src/sha256_builtin.c`, byte-identical to OpenSSL — the test suite checks
this) and **without** the anthropic adapter, so it pulls in neither OpenSSL nor
libcurl. The trace is written to Emscripten's in-memory filesystem and read
back by the page.

The glue is `web/flowc_wasm.c` and `web/flowd_wasm.c` — one small entry point
each. It is exercised natively (linked against `libflowc.a` / `libflowd.a`) as
part of normal development, so the WASM build differs only in the compiler.

## Build & serve

Needs [Emscripten](https://emscripten.org) (`emcc`) plus `flex` and
`bison >= 3` (the same parser-generator the native build uses).

```sh
web/build.sh                 # → web/flowc.{js,wasm}, web/flowd.{js,wasm}
python3 -m http.server -d web # then open http://localhost:8000
```

A `file://` open will not work — the modules are fetched over HTTP, so the page
must be served.
