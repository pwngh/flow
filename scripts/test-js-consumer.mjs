// test-npx.sh runs this module from the project that installed the tarball.
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, symlinkSync, writeFileSync } from 'node:fs';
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
  return markdown;
}

git('init', '--quiet', '-b', 'main');
const noPolicyHead = commit('No proof policy');
await assert.rejects(() => flow.prReceipt({ repo }), /\.flow\/prove\.json/);

mkdirSync(join(repo, '.flow'));
const checks = [{ name: 'head', argv: ['git', 'rev-parse', 'HEAD'] },
                { name: 'test', argv: ['sh', 'test.sh'] }];
writeFileSync(join(repo, '.flow/prove.json'), JSON.stringify({ checks }));
// The proof check records each invocation outside its snapshot, so an unnoticed
// rerun by the verifier is observable even if it returns the expected verdict.
const callsFile = resolve('check calls');
process.env.FLOW_FIXTURE_CHECK_CALLS = callsFile;
const recordCall = 'echo called >> "$FLOW_FIXTURE_CHECK_CALLS"\n';
writeFileSync(join(repo, 'test.sh'), recordCall + 'exit 0\n');
const passedHead = commit('Passing checks');
symlinkSync(join(repo, '.flow'), '-checkout link', 'dir');
// Git follows the link first, then ascends from .flow to the checkout.
const linkedPath = '-checkout link/..';
assert.equal(execFileSync('git', ['-C', linkedPath, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim(), passedHead);
const passed = await checkReceipt(passedHead, 0, linkedPath);
const prBody = `## Changes\n\nUpdate the fixtures.\n\n${passed}\n\n## Follow-up\n\nReview coverage.\n`;
assert.deepEqual(await flow.verifyPrReceipt({ repo: linkedPath, proof: prBody }),
                 { status: 'passed', head: passedHead });
const consumerDir = process.cwd();
try {
  process.chdir(repo);
  assert.deepEqual(await flow.verifyPrReceipt({ proof: prBody }), { status: 'passed', head: passedHead });
  await assert.rejects(() => flow.verifyPrReceipt({}), /proof/i);
  await assert.rejects(() => flow.verifyPrReceipt({ repo: 'https://github.com/pwngh/flow' }),
                       /GitHub PR URL/i);
} finally {
  process.chdir(consumerDir);
}

writeFileSync(join(repo, 'test.sh'), recordCall + 'exit 7\n');
const failedHead = commit('Failing test');
assert.match(verify(2).stderr, /head/i);
const failed = await checkReceipt(failedHead, 7);
assert.deepEqual(await flow.verifyPrReceipt({ repo, proof: failed }), { status: 'failed', head: failedHead });
assert.deepEqual(await flow.verifyPrReceipt({ repo, proof: prBody }),
                 { status: 'stale', head: failedHead, receiptHead: passedHead });

const invalid = { status: 'invalid', head: failedHead };
for (const proof of ['', 'No receipt supplied.']) {
  assert.deepEqual(await flow.verifyPrReceipt({ repo, proof }), { status: 'missing', head: failedHead });
}
for (const proof of ['<!-- flow-proof:v1 !!! -->', `${failed}\n${passed}`]) {
  assert.deepEqual(await flow.verifyPrReceipt({ repo, proof }), invalid);
}
// A rewritten head in an otherwise genuine envelope must fail authentication
// before the verifier can report a stale receipt for that head.
const forged = JSON.parse(readFileSync(receipt, 'utf8'));
forged.proof.head = passedHead;
const forgedMarker = `<!-- flow-proof:v1 ${Buffer.from(JSON.stringify(forged)).toString('base64')} -->`;
assert.deepEqual(await flow.verifyPrReceipt({ repo, proof: forgedMarker }), invalid);

await assert.rejects(() => flow.verifyPrReceipt({ repo: join(repo, 'missing checkout'), proof: passed }),
                     /git|checkout|repository/i);
const signerHome = process.env.FLOW_HOME;
const missingHome = resolve('../empty verifier state');
process.env.FLOW_HOME = missingHome;
try {
  await assert.rejects(() => flow.verifyPrReceipt({ repo, proof: failed }), /key/i);
  process.env.FLOW_KEY = Buffer.alloc(32, 9).toString('base64');
  assert.deepEqual(await flow.verifyPrReceipt({ repo, proof: failed }), invalid);
  assert.equal(existsSync(missingHome), false, 'read-only verification must not create signing state');
} finally {
  delete process.env.FLOW_KEY; // test-npx.sh starts the consumer without an environment key.
  process.env.FLOW_HOME = signerHome;
}
git('checkout', '--detach', '--quiet', noPolicyHead);
await assert.rejects(() => flow.verifyPrReceipt({ repo, proof: passed }), /\.flow\/prove\.json/);
assert.equal(readFileSync(callsFile, 'utf8'), 'called\ncalled\n', 'only the two proof generations run the check');
