#!/usr/bin/env node
/* scripts/record_examples.mjs — record real model answers for the playground's examples.
 *
 * A maintainer runs this once with their own Anthropic key; CI never does. It runs
 * every example in examples/ that calls a model() tool through the playground's
 * WebAssembly runtime, answers each model() call with Claude using the request
 * the page sends in live mode (web/lib/model.js), and writes
 * examples/recorded/<example>.json with the model and the date. That replaces a
 * synthetic placeholder. Each run makes one request per model() call.
 *
 *   web/build.sh
 *   ANTHROPIC_API_KEY=... node scripts/record_examples.mjs [--model <id>] [--only <example>]
 *
 * The key is read from the environment, sent only as the x-api-key header, and
 * never printed or written. ANTHROPIC_BASE_URL points the requests elsewhere (a
 * local fake, for testing this script).
 */
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(import.meta.url);
const { collect } = require(path.join(ROOT, 'web/gen_examples.js'));
const { modelRequestBody } = require(path.join(ROOT, 'web/lib/model.js'));
const { validate, recordedIndex } = require(path.join(ROOT, 'web/lib/recorded.js'));

const argv = process.argv.slice(2);
const opt = name => { const i = argv.indexOf(name); return i >= 0 ? argv[i + 1] : undefined; };
const MODEL = opt('--model') || 'claude-haiku-4-5';
const ONLY = opt('--only');
const KEY = process.env.ANTHROPIC_API_KEY || '';
const BASE = (process.env.ANTHROPIC_BASE_URL || 'https://api.anthropic.com').replace(/\/+$/, '');
if (!KEY) { console.error('record_examples: set ANTHROPIC_API_KEY'); process.exit(2); }
for (const f of ['flowc.js', 'flowd.js'])
  if (!fs.existsSync(path.join(ROOT, 'web', f))) { console.error(`record_examples: web/${f} missing; run web/build.sh`); process.exit(2); }

async function ask(call, types) {
  const r = await fetch(BASE + '/v1/messages', {
    method: 'POST',
    headers: { 'content-type': 'application/json', 'x-api-key': KEY, 'anthropic-version': '2023-06-01' },
    body: JSON.stringify(modelRequestBody(call, types, MODEL)),
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(`${call.name}: ${(j.error && j.error.message) || 'HTTP ' + r.status}`);
  if (j.stop_reason === 'max_tokens') throw new Error(`${call.name}: the answer was cut off`);
  const text = (j.content || []).filter(b => b.type === 'text').map(b => b.text).join('');
  JSON.parse(text);                                   /* throws if the model did not answer in JSON */
  return { text, usage: j.usage };
}

const flowc = await require(path.join(ROOT, 'web/flowc.js'))();
const flowd = await require(path.join(ROOT, 'web/flowd.js'))();
const owned = (mod, fn, args) => {
  const p = mod.ccall(fn, 'number', args.map(() => 'string'), args);
  if (!p) return null;
  const s = mod.UTF8ToString(p); mod._free(p); return s;
};

const today = new Date().toISOString().slice(0, 10);
let failed = 0, wrote = 0;
const examples = collect(), staged = {};
for (const [name, ex] of Object.entries(examples)) {
  if (ONLY && name !== ONLY) continue;
  const ir = owned(flowc, 'flow_compile', [ex.src]);
  if (ir === null) { console.error(`${name}: does not compile`); failed++; continue; }
  const irObj = JSON.parse(ir);
  const tools = Object.fromEntries((irObj.tools || []).map(t => [t.name, t]));
  if (!Object.values(tools).some(t => (t.effect || {}).level === 'model')) continue;

  /* The page's live-mode loop: run, answer the model calls the run asked for,
   * run again with those answers, until a run asks for nothing new. */
  const answers = new Map(), usages = new Map();      /* tool|args -> answer text, usage */
  let used, pending;
  try {
    for (let pass = 0; pass < 8; pass++) {
      used = new Map(); pending = new Map();
      globalThis.flowdServeTool = (tool, argsJson) => {
        const t = tools[tool];
        if (!t || (t.effect || {}).level !== 'model') return null;
        const k = tool + '|' + (argsJson || '');
        if (answers.has(k)) { used.set(k, { t, argsJson }); return answers.get(k); }
        pending.set(k, { name: tool, args: argsJson, output: t.output });
        return null;
      };
      const before = flowd.ccall('flow_suspension_token', 'string', [], []) || '';
      const out = owned(flowd, 'flow_run_hosted', [ir, ex.input, '/rec_' + name + '_' + pass]);
      if (!pending.size) {                            /* settled: Flow must have accepted every answer */
        const tok = out === null ? flowd.ccall('flow_suspension_token', 'string', [], []) || '' : '';
        if (out === null && (tok === '' || tok === before))
          throw new Error('Flow rejected the run: ' + flowd.ccall('flow_run_error', 'string', [], []));
        break;
      }
      for (const [k, call] of pending) {
        const a = await ask(call, irObj.types || []);
        answers.set(k, a.text); usages.set(k, a.usage);
      }
    }
    if (pending.size) throw new Error('model calls did not settle in 8 runs');
  } catch (e) {
    console.error(`${name}: ${e.message}`); failed++; continue;
  }
  if (!used.size) { console.log(`${name}: no model() call on its input, nothing to record`); continue; }

  const calls = [...used].map(([k, { t, argsJson }]) => ({
    tool: t.name, model_id: (t.effect || {}).model || '', output_type: t.output,
    args: JSON.parse(argsJson || '{}'), output: JSON.parse(answers.get(k)),
    ...(usages.get(k) ? { usage: usages.get(k) } : {}),
  }));
  const rec = validate({ format: 'flow-playground-recording', version: 1, source: 'model',
                         model: MODEL, recorded_at: today, calls }, name);
  staged[name] = rec;
  console.log(`${name}: ${calls.length} answer(s) from ${MODEL}`);
}
globalThis.flowdServeTool = undefined;
/* Write only a set that still builds: two examples may not record one call with
 * different answers (say, when --only replaces one of them). */
for (const n in staged) examples[n].recorded = staged[n];
try {
  recordedIndex(examples);
  fs.mkdirSync(path.join(ROOT, 'examples/recorded'), { recursive: true });
  for (const n in staged) {
    fs.writeFileSync(path.join(ROOT, 'examples/recorded', n + '.json'), JSON.stringify(staged[n], null, 2) + '\n');
    wrote++;
  }
} catch (e) { console.error(`record_examples: ${e.message}; nothing written, re-record the others too`); failed++; }
console.log(`record_examples: ${wrote} written, ${failed} failed`);
process.exit(failed ? 1 : 0);
