#!/usr/bin/env node
const { spawnSync } = require('node:child_process');
const { delimiter, isAbsolute, join } = require('node:path');

const root = join(__dirname, '..');
const prefix = process.env.FLOWD_PREFIX;
const candidates = [join(root, 'flowd/flowd')];
if (prefix && isAbsolute(prefix)) candidates.unshift(join(prefix, 'bin/flowd'));
const args = process.argv.slice(2);
// Verify Markdown with the package's matching helper even with an older SDK installed.
const prBody = args[0] === 'verify' && args.includes('--pr-body');
// Older native releases and the per-user Python proof shim can both be named flowd.
const native = !prBody && candidates.find(file => {
  const help = spawnSync(file, ['--help'], { encoding: 'utf8', timeout: 2000 });
  return help.status === 0 && /^  doctor +/m.test(help.stdout) && /^  rerun +/m.test(help.stdout);
});
const env = { ...process.env, FLOW_CLI_ENTRYPOINT: 'npx' };
// npm adds package-local .bin shims; resolve the proof interpreter outside them.
env.PATH = (env.PATH ?? '/usr/bin:/bin').split(delimiter)
  .filter(entry => isAbsolute(entry) && !entry.endsWith('/node_modules/.bin')).join(delimiter);
if (!env.PATH) env.PATH = '/usr/bin:/bin';
const runner = join(root, 'skills/flow-prove/scripts/flowd.py');
const result = native
  ? spawnSync(native, args, { stdio: 'inherit', env })
  : spawnSync('python3', ['-I', '-S', runner, ...args], { stdio: 'inherit', env });
if (result.error) {
  console.error(`flow: cannot start ${native || 'python3'} (${result.error.code}).`);
  process.exitCode = 2;
} else if (result.signal) {
  process.kill(process.pid, result.signal);
} else {
  process.exitCode = result.status;
}
