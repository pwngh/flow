import { execFile } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const cli = fileURLToPath(new URL('./bin/flow.js', import.meta.url));

async function prReceipt({ repo } = {}) {
  if (typeof repo !== 'string' || !repo.length) {
    throw new TypeError('flow.prReceipt requires a Git checkout path in { repo }.');
  }
  const args = [cli, 'prove', `--repo=${repo}`, '--format', 'markdown'];
  return new Promise((resolve, reject) => {
    execFile(process.execPath, args, { encoding: 'utf8' }, (error, stdout, stderr) => {
      // Prove exits 1 for completed checks with a failing verdict. Only the
      // runner owns the signed contents; return its stdout byte-for-byte.
      if ((!error || error.code === 1) && /\n<!-- flow-proof:v1 [A-Za-z0-9+/=]+ -->\r?\n?$/.test(stdout)) {
        resolve(stdout);
        return;
      }
      reject(new Error(stderr.trim() || error?.message || 'flow prove produced no complete PR receipt.', { cause: error }));
    });
  });
}

async function verifyPrReceipt({ repo = '.', proof } = {}) {
  if (typeof repo !== 'string' || !repo.length || typeof proof !== 'string') {
    throw new TypeError('Pass the PR Markdown as proof and, optionally, a local Git checkout path as repo.');
  }
  const args = [cli, 'verify', `--repo=${repo}`, '--pr-body'];
  const output = await new Promise((resolve, reject) => {
    const child = execFile(process.execPath, args, { encoding: 'utf8' }, (error, stdout, stderr) => {
      if (error) reject(new Error(stderr.trim() || error.message, { cause: error }));
      else resolve(stdout);
    });
    child.stdin.on('error', error => {
      // An early verifier exit reports its diagnostic through the callback.
      if (error.code !== 'EPIPE') reject(error);
    });
    child.stdin.end(proof, 'utf8');
  });
  return JSON.parse(output);
}

export const flow = { prReceipt, verifyPrReceipt };
