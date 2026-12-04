// test-npx.sh runs this module from the project that installed the tarball.
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdirSync, symlinkSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { flow } from '@pwngh/flow';

const repo = resolve('../repo with spaces');
const receipt = resolve('proof.json');
mkdirSync(repo);

const fixtureDate = '2026-12-04T00:00:00Z';
const gitEnv = { ...process.env, GIT_AUTHOR_DATE: fixtureDate, GIT_COMMITTER_DATE: fixtureDate };

function git(...args) {
  return execFileSync('git', args, { cwd: repo, env: gitEnv, encoding: 'utf8' }).trim();
}

function commit(message) {
  git('add', '.');
  git('-c', 'user.name=Flow', '-c', 'user.email=flow@example.org', '-c', 'commit.gpgsign=false',
      'commit', '--allow-empty', '-qm', message);
  return git('rev-parse', 'HEAD');
}

function verify(status) {
  const result = spawnSync('node_modules/.bin/flow', ['verify', receipt, '--repo', repo],
                           { encoding: 'utf8' });
  assert.equal(result.status, status, result.error?.message || result.stderr || result.stdout);
  return result;
}

async function checkReceipt(head, exitCode, checkoutPath = repo) {
  const status = exitCode === 0 ? 'passed' : 'failed';
  const markdown = await flow.prReceipt({ repo: checkoutPath });
  assert.equal(typeof markdown, 'string');
  assert.ok(markdown.includes(`Flow proof ${status} for \`${head}\``));
  const testRow = markdown.split('\n').find(line => line.startsWith('| `test` |'));
  assert.ok(testRow?.endsWith(`| ${exitCode} |`), 'render the observed test exit in the table');
  const markers = [...markdown.matchAll(/^<!-- flow-proof:v1 ([A-Za-z0-9+/=]+) -->$/gm)];
  assert.equal(markers.length, 1, 'one receipt marker in the PR body');
  const bytes = Buffer.from(markers[0][1], 'base64');
  writeFileSync(receipt, bytes);
  const verified = JSON.parse(verify(exitCode === 0 ? 0 : 1).stdout);
  assert.equal(verified.head, head);
  assert.equal(verified.status, status);
  const checks = JSON.parse(bytes).proof.checks.map(({ name, exit_code }) => [name, exit_code]);
  assert.deepEqual(checks, [['head', 0], ['test', exitCode]]);
  console.log(`prReceipt ${status}: ${head} (head=0, test=${exitCode})`);
}

git('init', '--quiet', '-b', 'main');
commit('No proof policy');
await assert.rejects(() => flow.prReceipt({ repo }), /\.flow\/prove\.json/);

mkdirSync(join(repo, '.flow'));
const checks = [{ name: 'head', argv: ['git', 'rev-parse', 'HEAD'] },
                { name: 'test', argv: ['sh', 'test.sh'] }];
writeFileSync(join(repo, '.flow/prove.json'), JSON.stringify({ checks }));
writeFileSync(join(repo, 'test.sh'), 'exit 0\n');
const passedHead = commit('Passing checks');
symlinkSync(join(repo, '.flow'), '-checkout link', 'dir');
// Git follows the link first, then ascends from .flow to the checkout.
const linkedPath = '-checkout link/..';
assert.equal(execFileSync('git', ['-C', linkedPath, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim(), passedHead);
await checkReceipt(passedHead, 0, linkedPath);

writeFileSync(join(repo, 'test.sh'), 'exit 7\n');
const failedHead = commit('Failing test');
assert.match(verify(2).stderr, /head/i);
await checkReceipt(failedHead, 7);
