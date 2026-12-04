#!/bin/sh
# Exercise the package from a consumer repo, using a fresh offline npm cache.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export npm_config_cache="$work/npm-cache" npm_config_offline=true npm_config_audit=false
export FLOW_HOME="$work/state"
unset FLOWD_PREFIX FLOW_KEY

cd "$work"
tarball=$(npm pack --silent --ignore-scripts "$root")
git init --quiet sample
cd sample
printf '%s\n' '{"private":true}' > package.json
npm install --silent --save-dev --ignore-scripts "../$tarball"
mkdir .flow
printf '%s\n' '{"checks":[{"name":"head","argv":["git","rev-parse","HEAD"]}]}' > .flow/prove.json
git add .flow/prove.json package.json package-lock.json
git -c user.name=Flow -c user.email=flow@example.org -c commit.gpgsign=false commit -qm 'Test Flow'

# npm prepends the project's .bin path. Its python3 cannot run the signer.
printf '#!/bin/sh\nexit 99\n' > node_modules/.bin/python3
chmod +x node_modules/.bin/python3
npx flow prove > "$work/result.json"
receipt=$(node -p "require(process.argv[1]).receipt" "$work/result.json")
npx flow verify "$receipt" --check-logs > /dev/null
npx flow doctor > "$work/doctor.json"
node -e "if (require(process.argv[1]).checks.runner.entrypoint !== 'npx') process.exit(1)" "$work/doctor.json"
if npx flow verify missing.json > /dev/null 2>&1; then
    echo 'the CLI accepted a missing receipt' >&2
    exit 1
fi

# Resolve the ESM import from the installed tarball in this consumer project.
cp "$root/scripts/test-js-consumer.mjs" .
node test-js-consumer.mjs

# Test Git-based npx resolution against the unpacked release in a local Git
# remote. This exercises npm's inferred binary name without publishing.
cd "$work"
tar -xzf "$tarball"
git -C package init --quiet
git -C package add .
git -C package -c user.name=Flow -c user.email=flow@example.org -c commit.gpgsign=false commit -qm 'Test package'
npx --yes "git+file://$work/package" doctor --repo "$work/sample" > "$work/from-git.json"
node -e "if (require(process.argv[1]).checks.runner.entrypoint !== 'npx') process.exit(1)" "$work/from-git.json"

# A native SDK prefix delegates through the compiled binary, including its
# IR commands. Exercise both its proof helper and a native-only command.
if [ -x "$root/flowd/flowd" ]; then
    mkdir -p prefix/bin
    ln -s "$root/flowd/flowd" prefix/bin/flowd
    export FLOWD_PREFIX="$work/prefix"
    cd sample
    npx flow doctor > "$work/native.json"
    node -e "if (require(process.argv[1]).checks.runner.entrypoint !== 'native') process.exit(1)" "$work/native.json"
    npx flow --load-ir "$root/flowd/tests/cli/claim.ir.json" >/dev/null
fi
