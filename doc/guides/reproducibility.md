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
bytes. Reading is not side-effect-free, though: opening a trace
appends an access record to an `audit.log` inside that trace
directory, so consuming a trace adds to it (the recorded
manifest, nodes, and values are unchanged). The test drivers pin
both env vars so goldens stay stable across machines.
