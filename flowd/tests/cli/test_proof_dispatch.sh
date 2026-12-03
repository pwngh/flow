#!/bin/sh
# Exercise the native-to-skill handoff from outside the Flow installation.
# The same test runs against the unpacked release archive.
set -eu
binary=$1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
ln -s "$binary" flowd
printf '#!/bin/sh\nexit 99\n' > python3
chmod +x python3
printf 'raise RuntimeError("unexpected import from working directory")\n' > json.py
export PATH=.:"$PATH" PYTHONPATH="$work"

./flowd doctor --help >/dev/null
./flowd prove --help >/dev/null
./flowd verify --help >/dev/null
if ./flowd verify missing-receipt.json >/dev/null 2>&1; then
    echo 'flowd verify accepted a missing receipt' >&2
    exit 1
fi

# Use a private receipt key and an actual committed check, also on release CI.
unset FLOW_KEY
export FLOW_HOME="$work/state"
git init -q sample
mkdir -p sample/.flow
printf '%s\n' '{"checks":[{"name":"head","argv":["git","rev-parse","HEAD"]}]}' > sample/.flow/prove.json
git -C sample add .flow/prove.json
git -C sample -c user.name=Flow -c user.email=flow@example.org -c commit.gpgsign=false commit -qm 'Add proof policy'
./flowd prove --repo sample > result.json
set -- "$FLOW_HOME"/proofs/run-*/receipt.json
test "$#" = 1
./flowd verify "$1" --repo sample --check-logs >/dev/null
test "$(cat "$(dirname "$1")/head.stdout")" = "$(git -C sample rev-parse HEAD)"
./flowd doctor --repo sample > diagnosis.json
grep -q '"entrypoint": "native"' diagnosis.json
