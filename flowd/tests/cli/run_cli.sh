#!/bin/sh
#
# tests/cli/run_cli.sh — tests for the flowd subcommands that read
# recorded runs: trace, rerun and eval.
#
# Records a run of tests/cli/claim.ir.json with `flowd run` under a
# pinned clock and execution id, then checks each subcommand's stdout
# against a golden under tests/cli/expected/, its exit code, and its
# error text on bad input. Prints one `cli/<name>  ok|FAIL` line per
# check.
#
# Invoked by tests/run.sh. Runs standalone too:
# `cd flowd && ./tests/cli/run_cli.sh`.
#
# Determinism: pins SOURCE_DATE_EPOCH=0, FLOWD_EXECUTION_ID_SUFFIX and
# LC_ALL=C. Every path handed to flowd is relative, so no golden holds
# a machine-specific path.

set -u

cd "$(dirname "$0")/../.." || exit 2

SOURCE_DATE_EPOCH=0
export SOURCE_DATE_EPOCH
FLOWD_EXECUTION_ID_SUFFIX=abcdef
export FLOWD_EXECUTION_ID_SUFFIX
LC_ALL=C
export LC_ALL

IR=tests/cli/claim.ir.json
EXPECTED=tests/cli/expected
WORK=tests/cli/work
INPUT='{"id":"C-17","amount":750}'

PASS=0
FAIL=0

pass() {
    PASS=$((PASS + 1))
    printf 'cli/%s  ok\n' "$1"
}

fail() {
    FAIL=$((FAIL + 1))
    printf 'cli/%s  FAIL  %s\n' "$1" "$2"
    [ -s "$WORK/detail" ] && sed 's/^/    /' < "$WORK/detail" | head -40
    : > "$WORK/detail"
}

# expect_out NAME GOLDEN EXIT CMD...
# The command must exit with EXIT and print exactly GOLDEN on stdout.
expect_out() {
    name=$1; golden=$2; want=$3; shift 3
    "$@" > "$WORK/out" 2> "$WORK/err"
    got=$?
    if [ "$got" != "$want" ]; then
        cp "$WORK/err" "$WORK/detail"
        fail "$name" "exit $got, want $want"
    elif ! diff -u "$golden" "$WORK/out" > "$WORK/detail" 2>&1; then
        fail "$name" "stdout differs from $golden"
    else
        pass "$name"
    fi
}

# expect_err NAME EXIT TEXT CMD...
# The command must exit with EXIT, print TEXT somewhere on stderr, and
# print nothing on stdout.
expect_err() {
    name=$1; want=$2; text=$3; shift 3
    "$@" > "$WORK/out" 2> "$WORK/err"
    got=$?
    if [ "$got" != "$want" ]; then
        cp "$WORK/err" "$WORK/detail"
        fail "$name" "exit $got, want $want"
    elif ! grep -qF -- "$text" "$WORK/err"; then
        cp "$WORK/err" "$WORK/detail"
        fail "$name" "stderr lacks '$text'"
    elif [ -s "$WORK/out" ]; then
        cp "$WORK/out" "$WORK/detail"
        fail "$name" "stdout not empty"
    else
        pass "$name"
    fi
}

# stderr_has NAME TEXT
# The stderr of the command the last check ran must contain TEXT.
stderr_has() {
    if grep -qF -- "$2" "$WORK/err"; then
        pass "$1"
    else
        cp "$WORK/err" "$WORK/detail"
        fail "$1" "stderr lacks '$2'"
    fi
}

rm -rf "$WORK"
mkdir -p "$WORK"
: > "$WORK/detail"

if sh tests/cli/test_proof_dispatch.sh "$(pwd)/flowd" > "$WORK/detail" 2>&1; then
    pass proof_dispatch
else
    fail proof_dispatch "installed proof commands did not dispatch"
fi

# Record the run every check below reads.
if ! ./flowd run "$IR" --input "$INPUT" --trace-dir "$WORK/orig" \
        > "$WORK/out" 2> "$WORK/err"; then
    cp "$WORK/err" "$WORK/detail"
    fail record "flowd run failed"
    printf '\ncli PASS %d  FAIL %d\n' "$PASS" "$FAIL"
    exit 1
fi
RUN=$WORK/orig/adjudicate/exec_1970_01_01_abcdef

# ---------------------------------------------------------------------
# trace
# ---------------------------------------------------------------------

expect_out trace_text "$EXPECTED/trace.out"      0 ./flowd trace "$RUN"
expect_out trace_json "$EXPECTED/trace.json.out" 0 ./flowd trace "$RUN" --json

# A value longer than the text view's limit is cut and its size shown;
# --json still prints it whole.
long=$(printf '%0300d' 0)
./flowd run "$IR" --input "{\"id\":\"$long\",\"amount\":1}" \
    --trace-dir "$WORK/long" > /dev/null 2>&1
LONG_RUN=$WORK/long/adjudicate/exec_1970_01_01_abcdef
if ./flowd trace "$LONG_RUN" 2> "$WORK/err" | grep -q ' \.\.\. (309 bytes)$' \
   && ./flowd trace "$LONG_RUN" --json 2>> "$WORK/err" | grep -qF "$long"; then
    pass trace_long_value
else
    cp "$WORK/err" "$WORK/detail"
    fail trace_long_value "long value not cut in text or not whole in JSON"
fi

expect_err trace_no_args      2 'trace <trace_dir>'      ./flowd trace
expect_err trace_extra_arg    2 "unexpected argument"    ./flowd trace "$RUN" extra
expect_err trace_missing_dir  2 'R301'                   ./flowd trace "$WORK/no-such-dir"
# A directory that exists but holds no manifest is not a trace.
expect_err trace_not_a_trace  2 'no manifest'            ./flowd trace "$WORK/orig"

# A trace whose manifest lists a node that is not on disk.
cp -R "$RUN" "$WORK/broken"
rm -f "$WORK/broken/nodes/n2.json"
expect_err trace_missing_node 2 'cannot read nodes/n2.json' ./flowd trace "$WORK/broken"

# ---------------------------------------------------------------------
# rerun
# ---------------------------------------------------------------------

RERUN=$WORK/rerun/adjudicate/exec_1970_01_01_abcdef

# Restore-only: no host, no stubs, same output, and a new trace whose
# steps are all marked as restored.
expect_out rerun_restore "$EXPECTED/rerun.out" 0 \
    ./flowd rerun "$IR" "$RUN" --trace-dir "$WORK/rerun"
stderr_has rerun_reports_dir "trace written to $RERUN"
expect_out rerun_trace_view "$EXPECTED/rerun.trace.out" 0 ./flowd trace "$RERUN"
if ./flowd replay "$RUN" "$RERUN" > "$WORK/out" 2> "$WORK/err"; then
    pass rerun_matches_original
else
    cp "$WORK/out" "$WORK/detail"
    fail rerun_matches_original "flowd replay reports a divergence"
fi

# With the execution id pinned a second rerun rewrites the same
# directory. It must still be found and reported.
expect_out rerun_again "$EXPECTED/rerun.out" 0 \
    ./flowd rerun "$IR" "$RUN" --trace-dir "$WORK/rerun"
stderr_has rerun_again_reports_dir "trace written to $RERUN"

expect_err rerun_no_args      2 'rerun <ir.json> <trace_dir>' ./flowd rerun
expect_err rerun_one_arg      2 'rerun <ir.json> <trace_dir>' ./flowd rerun "$IR"
expect_err rerun_missing_dir  2 'R301' \
    ./flowd rerun "$IR" "$WORK/no-such-dir" --trace-dir "$WORK/rerun-bad"
expect_err rerun_not_a_trace  2 'no manifest' \
    ./flowd rerun "$IR" "$WORK/orig" --trace-dir "$WORK/rerun-bad"
expect_err rerun_missing_ir   1 'cannot open file' \
    ./flowd rerun "$WORK/no-such.ir.json" "$RUN" --trace-dir "$WORK/rerun-bad"
# An IR that does not declare the recorded flow.
expect_err rerun_wrong_ir     1 "records flow 'adjudicate'" \
    ./flowd rerun tests/fixtures/onboard_v1.ir.json "$RUN" \
        --trace-dir "$WORK/rerun-bad"
# An IR whose flow feeds a step a different input than the record holds.
expect_err rerun_drifted_ir   1 'R157' \
    ./flowd rerun tests/cli/claim_drift.ir.json "$RUN" \
        --trace-dir "$WORK/rerun-bad"
# With the execution id pinned, the new trace may not go under the root
# that holds the original: it would get the original's directory.
expect_err rerun_same_root    2 'holds the original trace' \
    ./flowd rerun "$IR" "$RUN" --trace-dir "$WORK/orig"
# Unpinned, the new trace gets a fresh id, so a rerun's own trace can be
# rerun into the root that holds it.
expect_out rerun_same_root_unpinned "$EXPECTED/rerun.out" 0 \
    env FLOWD_EXECUTION_ID_SUFFIX= \
    ./flowd rerun "$IR" "$RERUN" --trace-dir "$WORK/rerun"

# --model without a host: only the built-in adapter can serve it.
expect_err rerun_model_no_provider 2 'needs a host that registers a provider' \
    ./flowd rerun "$IR" "$RUN" --model other-model-1 --trace-dir "$WORK/rerun-bad"
expect_err rerun_model_no_key 2 'needs ANTHROPIC_API_KEY' \
    env -u ANTHROPIC_API_KEY \
    ./flowd rerun "$IR" "$RUN" --model claude-3-5-sonnet --trace-dir "$WORK/rerun-bad"

# ---------------------------------------------------------------------
# eval
# ---------------------------------------------------------------------

# Three completed runs of the flow, each under its own execution id:
# amounts 750, 60 and 2000 give tiers 2, 1 and 3.
record_as() {
    FLOWD_EXECUTION_ID_SUFFIX=$1 ./flowd run "$IR" \
        --input "{\"id\":\"C-$2\",\"amount\":$2}" \
        --trace-dir "$WORK/many" > /dev/null 2>&1
}
record_as aaaaa1 750
record_as aaaaa2 60
record_as aaaaa3 2000
# Two runs eval must skip: one that did not complete, and one of a
# flow the IR does not declare. Both are copies with one manifest field
# changed.
FIRST=$WORK/many/adjudicate/exec_1970_01_01_aaaaa1
cp -R "$FIRST" "$WORK/many/adjudicate/exec_1970_01_01_aaaaa4"
sed 's/"status": "complete"/"status": "suspended"/' "$FIRST/manifest.json" \
    > "$WORK/many/adjudicate/exec_1970_01_01_aaaaa4/manifest.json"
mkdir -p "$WORK/many/other"
cp -R "$FIRST" "$WORK/many/other/exec_1970_01_01_aaaaa5"
sed 's/"flow": "adjudicate"/"flow": "other"/' "$FIRST/manifest.json" \
    > "$WORK/many/other/exec_1970_01_01_aaaaa5/manifest.json"

# Same IR: every run restores to the same output. Exit 0.
expect_out eval_same "$EXPECTED/eval.same.out" 0 \
    ./flowd eval "$IR" "$WORK/many" --trace-dir "$WORK/eval-same"

# New tier thresholds: 750 and 60 land in another tier, 2000 does not.
# Exit 1, and the output step is the one that changed.
expect_out eval_changed "$EXPECTED/eval.changed.out" 1 \
    ./flowd eval tests/cli/claim_v2.ir.json "$WORK/many" \
        --trace-dir "$WORK/eval-v2"
expect_out eval_changed_json "$EXPECTED/eval.changed.json.out" 1 \
    ./flowd eval tests/cli/claim_v2.ir.json "$WORK/many" \
        --trace-dir "$WORK/eval-v2" --json

# <traces_dir> may be one flow's directory, or one run's directory.
expect_out eval_flow_dir "$EXPECTED/eval.flow_dir.out" 0 \
    ./flowd eval "$IR" "$WORK/many/adjudicate" --trace-dir "$WORK/eval-flow"
expect_out eval_one_run "$EXPECTED/eval.one_run.out" 1 \
    ./flowd eval tests/cli/claim_v2.ir.json "$FIRST" --trace-dir "$WORK/eval-one"

# An IR that feeds a step another input: no run can be restored. That
# is a failed evaluation (exit 2), not a changed result (exit 1).
expect_out eval_drifted_ir "$EXPECTED/eval.failed.out" 2 \
    ./flowd eval tests/cli/claim_drift.ir.json "$WORK/many" \
        --trace-dir "$WORK/eval-drift"
stderr_has eval_drifted_ir_says_why '3 runs could not be replayed'

# An IR that declares none of the recorded flows: nothing to replay.
expect_out eval_wrong_ir "$EXPECTED/eval.wrong_ir.out" 2 \
    ./flowd eval tests/fixtures/onboard_v1.ir.json "$WORK/many" \
        --trace-dir "$WORK/eval-wrong"
stderr_has eval_wrong_ir_says_why 'could be replayed with tests/fixtures/onboard_v1.ir.json'

mkdir -p "$WORK/empty"
expect_err eval_no_args      2 'eval <ir.json> <traces_dir>' ./flowd eval
expect_err eval_one_arg      2 'eval <ir.json> <traces_dir>' ./flowd eval "$IR"
expect_err eval_missing_dir  2 'no recorded runs under' \
    ./flowd eval "$IR" "$WORK/no-such-dir" --trace-dir "$WORK/eval-bad"
expect_err eval_empty_dir    2 'no recorded runs under' \
    ./flowd eval "$IR" "$WORK/empty" --trace-dir "$WORK/eval-bad"
expect_err eval_missing_ir   2 'cannot open file' \
    ./flowd eval "$WORK/no-such.ir.json" "$WORK/many" --trace-dir "$WORK/eval-bad"
expect_err eval_same_root    2 'holds the original traces' \
    ./flowd eval "$IR" "$WORK/many" --trace-dir "$WORK/many"
expect_err eval_model_no_provider 2 'needs a host that registers a provider' \
    ./flowd eval "$IR" "$WORK/many" --model other-model-1 --trace-dir "$WORK/eval-bad"

printf '\ncli PASS %d  FAIL %d\n' "$PASS" "$FAIL"
[ "$FAIL" = "0" ]
