# Using flowc, flowd and libflowd

Compile a `.flow` source to IR:

```
flowc adjudicate.flow -o adjudicate.ir.json
```

Run the IR. For a quick end-to-end execution from the command
line, `flowd run` executes a flow against deterministic,
type-directed stub tools and writes a full trace:

```
flowd run adjudicate.ir.json --input '{...}'
```

The flow's own logic (expressions, pipelines, conditionals,
`match`) runs for real; only the tool implementations are
stubbed, so this is a smoke/dry execution. With no `--input`,
a default input is synthesized from the flow's parameter types;
`--flow` selects a flow in a multi-flow IR and `--trace-dir`
chooses the trace root (default `./traces`).

For real tool behavior, execution happens through `libflowd`,
directly via its C ABI. (The Python and TypeScript bindings in
`bindings/` wrap that same C ABI and provide a working runtime.)
The host loads the IR with `flowd_load_ir`, registers tool and
model implementations with `flowd_register_tool` /
`flowd_register_model`, calls `flowd_run` with an input, and
receives an output. Either way the runtime writes one trace per
execution under `traces/<flow_name>/<execution_id>/`.

Replay a recorded trace against a different model with the
originally captured inputs. Like execution, replay happens
through the library:

```c
flowd_replay(rt, "adjudicate",
             "traces/adjudicate/exec_2026_05_26_a3f2b1",
             "traces_replay", "openai/gpt-5/2026-11-15");
```

The runtime restores Level 0/1 nodes from the recorded trace
and re-invokes only Level 2 (model) nodes against the new model
with the recorded inputs. Level 3 (mutation) nodes are never
re-invoked: re-running a mutation would repeat its side effect
(resend the email, rewrite the row), so replay restores them
from the trace instead. The IR carries each node's effect level,
so a model upgrade can be re-checked without the caller tracking
which nodes touch the outside world.

Diff an original and its replay to surface per-node
differences — the standalone `flowd` binary takes two trace
directories:

```
flowd diff traces/adjudicate/exec_2026_05_26_a3f2b1 \
           traces_replay/adjudicate/exec_2026_11_20_replay
```

The planned trace UI will render the same data graphically over
any trace directory.
