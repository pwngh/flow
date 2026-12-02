# Reproducibility

The reproducibility contract runs end to end. flowc's IR is
byte-deterministic for a given input. flowd's binary is
byte-identical for a pinned toolchain, and flowd's traces are
byte-identical for identical inputs once the two sources of
per-run variation are pinned: the wall clock
(`SOURCE_DATE_EPOCH`) and the otherwise-random execution-id
suffix (`FLOWD_EXECUTION_ID_SUFFIX` — in production it keeps
concurrent runs' ids unique, so it is pinned only for testing).
A flow that calls a model is nondeterministic by nature and is
excluded from this guarantee. Every downstream consumer —
replay, diff, and the planned trace UI — therefore reads stable
bytes. Reading a trace never changes it; an audit of reads is
opt-in and goes to the file `FLOWD_AUDIT_LOG` names, outside every
trace. The test drivers pin
both env vars so goldens stay stable across machines.
