/* web/check_keys.js — static check of where the playground sends the API key.
 *
 * Reads web/index.html and web/lib/*.js, with comments removed, and fails when:
 *   - a fetch( call does not take a single string literal under
 *     https://api.anthropic.com/ as its first argument (whitespace and line
 *     breaks included),
 *   - another way to reach the network or to store data appears
 *     (XMLHttpRequest, WebSocket, EventSource, sendBeacon, dynamic import(),
 *     indexedDB, caches, serviceWorker, document.cookie, or a script, link,
 *     image or frame from another host),
 *   - a line that uses the key (apiKey, or the #apikey field) is not one of the
 *     reviewed lines below. They set it from the field, send it as the x-api-key
 *     header, and test whether it is set. A new use fails until someone reviews
 *     it and adds the line here.
 * It reads source text, so it covers the code it can see. browser_check.mjs
 * watches a real run.
 *
 *   node web/check_keys.js
 */
const fs = require('fs');
const path = require('path');

const files = [path.join(__dirname, 'index.html')];
const lib = path.join(__dirname, 'lib');
if (fs.existsSync(lib))
  for (const f of fs.readdirSync(lib).sort()) if (f.endsWith('.js')) files.push(path.join(lib, f));

/* Each reviewed line that touches the key, and how many times it may appear. */
const KEY_LINES = new Map([
  ["#apikey { width:190px; }", 1],
  ['<input id="apikey" type="password" autocomplete="off" spellcheck="false"', 1],
  ["let apiKey = '', curModel = 'claude-haiku-4-5';", 1],
  ["'x-api-key': apiKey,", 1],                                   /* the header in fetchModelOutput */
  ["$('apikey').addEventListener('input', e => {", 1],
  ['apiKey = e.target.value.trim();', 1],
  ['if (apiKey) {', 2],
  ['if (!apiKey) { runAll(); if (lastIR) snapshotCurrent(); return; }', 1],
  ["if (apiKey && t && t.level === 'model') {", 1],
  ["if (servedRecorded && !apiKey && t && t.level === 'model') {", 1],   /* keyless: a recorded answer */
  ["if (apiKey || !$('live').checked) return;", 1],
  ["$('replay').disabled = !!apiKey;", 2],
  ["$('live').disabled = !!apiKey;", 1],
  ["$('replay').disabled = !lastIR || !!apiKey;", 1],
]);
const FORBIDDEN = ['XMLHttpRequest', 'WebSocket', 'EventSource', 'sendBeacon', 'indexedDB',
                   'caches', 'serviceWorker', 'document.cookie', 'cookieStore'];

/* The key's two sensitive lines must sit where they were reviewed: the value is
 * read only in the key field's input handler, and sent only in the headers of
 * the one fetch to the Messages API. */
const KEY_SHAPES = [
  [/\$\('apikey'\)\.addEventListener\('input', e => \{\s*apiKey = e\.target\.value\.trim\(\);/g,
   'apiKey is set first thing in the key field input handler'],
  [/fetch\('https:\/\/api\.anthropic\.com\/v1\/messages', \{\s*method: 'POST',\s*headers: \{\s*'content-type': 'application\/json',\s*'x-api-key': apiKey,/g,
   "'x-api-key': apiKey is in the headers of the fetch to /v1/messages"],
];

/* Remove block and line comments, keeping line breaks so line numbers hold. A
 * comment must start a line or follow whitespace or punctuation, so a URL keeps
 * its // and an attribute like accept="image/*" is not taken for a comment. A
 * removed comment may not hold anything the checks below look for. */
const COMMENT = /(^|[\s;{}(),])(\/\*[\s\S]*?\*\/|\/\/[^\n]*)/g;
const stripComments = s => s.replace(COMMENT, (_, pre, c) => pre + c.replace(/[^\n]/g, ' '));
const HIDDEN = new RegExp('\\bfetch\\s*[(;=):.]|apiKey|apikey|\\bimport\\s*\\(|' +
  FORBIDDEN.map(a => '\\b' + a.replace('.', '\\.') + '\\b').join('|'));
const hiddenInComments = s => [...s.matchAll(COMMENT)]
  .filter(m => HIDDEN.test(m[2])).map(m => m[2].split('\n')[0]);

let fails = 0;
const fail = (file, n, msg) => {
  console.log(`  FAIL ${path.relative(path.dirname(__dirname), file)}:${n}: ${msg}`);
  fails++;
};
const lineOf = (text, i) => text.slice(0, i).split('\n').length;
const used = new Map();

for (const file of files) {
  const raw = fs.readFileSync(file, 'utf8');
  for (const c of hiddenInComments(raw)) fail(file, '-', `a comment holds code the check looks for: ${c}`);
  const text = stripComments(raw);
  if (file === files[0])
    for (const [re, what] of KEY_SHAPES)
      if ((text.match(re) || []).length !== 1) fail(file, '-', `expected exactly once: ${what}`);

  for (const m of text.matchAll(/\bfetch\b/g)) {
    const call = text.slice(m.index).match(/^fetch\s*\(\s*(['"])(https:\/\/api\.anthropic\.com\/[^'"`$\\\s]*)\1\s*[,)]/);
    if (!call) fail(file, lineOf(text, m.index),
      `fetch must take one literal https://api.anthropic.com/ URL: ${text.slice(m.index, m.index + 60).split('\n')[0]}`);
  }
  for (const api of FORBIDDEN)
    for (const m of text.matchAll(new RegExp('\\b' + api.replace('.', '\\.') + '\\b', 'g')))
      fail(file, lineOf(text, m.index), `${api} is not allowed`);
  for (const m of text.matchAll(/\bimport\s*\(/g)) fail(file, lineOf(text, m.index), 'dynamic import() is not allowed');
  for (const m of text.matchAll(/<(?:script|link|img|iframe)\b[^>]*\b(?:src|href)\s*=\s*["']?([^"'\s>]+)/gi))
    if (/^(?:[a-z]+:)?\/\//i.test(m[1])) fail(file, lineOf(text, m.index), `loads ${m[1]} from another host`);

  text.split('\n').forEach((raw, i) => {
    if (!/apiKey|apikey/i.test(raw.replace(/x-api-key/g, ''))) return;
    const line = raw.trim();
    if (!KEY_LINES.has(line)) { fail(file, i + 1, `unreviewed use of the API key: ${line}`); return; }
    used.set(line, (used.get(line) || 0) + 1);
  });
}
for (const [line, max] of KEY_LINES)
  if ((used.get(line) || 0) > max) fail(files[0], '-', `reviewed line appears ${used.get(line)} times, at most ${max}: ${line}`);

console.log(fails ? `check_keys: ${fails} problem(s)` :
  `check_keys: ok (${files.length} file(s); fetch only to https://api.anthropic.com/; every use of the key is a reviewed line)`);
process.exit(fails ? 1 : 0);
