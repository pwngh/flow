/* web/verify.js — node smoke test for the WASM playground modules.
 *
 * Run after web/build.sh (CI does both). Compiles examples/triage.flow through
 * flowc.wasm and runs it through flowd.wasm, asserting the known outputs, then
 * checks that web/examples.js matches examples/, that every example in it
 * compiles and runs with its input, and that its recorded model answers are
 * used. Exits
 * non-zero on any mismatch, so a regression in the glue, stub host, or build
 * fails CI rather than silently shipping a broken playground.
 */
const fs = require('fs');
const path = require('path');
const ROOT = path.resolve(__dirname, '..');
const createFlowc = require('./flowc.js');
const createFlowd = require('./flowd.js');
const Recorded = require('./lib/recorded.js');

let fails = 0;
function check(label, got, want) {
  const ok = got === want;
  console.log(`  ${ok ? 'ok  ' : 'FAIL'} ${label}: ${JSON.stringify(got)}` +
              (ok ? '' : ` (want ${JSON.stringify(want)})`));
  if (!ok) fails++;
}

(async () => {
  const c = await createFlowc();
  const d = await createFlowd();

  const compile = s => {
    const p = c.ccall('flow_compile', 'number', ['string'], [s]);
    if (!p) return { err: c.ccall('flow_compile_error', 'string', [], []) };
    const ir = c.UTF8ToString(p); c._free(p); return { ir };
  };
  const run = (ir, inp) => {
    const p = d.ccall('flow_run', 'number', ['string', 'string', 'string'], [ir, inp, '/trace']);
    if (!p) return { err: d.ccall('flow_run_error', 'string', [], []) };
    const out = d.UTF8ToString(p); d._free(p); return { out };
  };

  const r = compile(fs.readFileSync(path.join(ROOT, 'examples/triage.flow'), 'utf8'));
  if (r.err) { console.log('compile failed:\n' + r.err); process.exit(1); }

  check('triage(750)', run(r.ir, '750').out, '2');
  check('triage(50)',  run(r.ir, '50').out,  '1');

  /* The examples menu is generated from examples/ (web/gen_examples.js), and
   * index.html holds no flow of its own. Every example compiles and runs (or
   * suspends) on its input. */
  check('index.html declares no inline example flows',
        /^\s*tool\s+\w+\(/m.test(fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8')), false);
  const generated = require('./gen_examples.js').generate();
  check('web/examples.js matches examples/ (run web/build.sh)',
        fs.readFileSync(path.join(__dirname, 'examples.js'), 'utf8') === generated, true);
  const EXAMPLES = require('./examples.js');
  for (const [name, ex] of Object.entries(EXAMPLES)) {
    const x = compile(ex.src);
    if (x.err) { check(`example ${name} compiles`, x.err, null); continue; }
    globalThis.flowdServeTool = () => null;
    const before = d.ccall('flow_suspension_token', 'string', [], []) || '';
    const p = d.ccall('flow_run_hosted', 'number', ['string', 'string', 'string'], [x.ir, ex.input, '/ex_' + name]);
    const out = p ? d.UTF8ToString(p) : null; if (p) d._free(p);
    const tok = p ? '' : d.ccall('flow_suspension_token', 'string', [], []) || '';
    const suspended = tok !== '' && tok !== before;
    check(`example ${name} runs on its input`, out !== null || suspended, true);

    /* Recorded model answers (examples/recorded/), served the way the page serves
     * them: every recorded call is made by the example, one answer at least
     * differs from the stub default, and Flow accepts them (the run completes or
     * suspends, rather than failing a type check). */
    if (!ex.recorded) continue;
    const tools = Object.fromEntries((JSON.parse(x.ir).tools || []).map(t => [t.name, t]));
    const dp = d.ccall('flow_tool_defaults', 'number', ['string'], [x.ir]);
    const stub = JSON.parse(d.UTF8ToString(dp)); d._free(dp);
    const index = Recorded.recordedIndex({ [name]: ex });
    const served = new Set();
    globalThis.flowdServeTool = (tool, argsJson) => {
      const t = tools[tool] || {}, eff = t.effect || {};
      if (eff.level !== 'model') return null;
      const rec = Recorded.recordedAnswer(index, tool, eff.model, t.output, argsJson);
      if (rec) served.add(rec.key);
      return rec ? rec.output : null;
    };
    const before2 = d.ccall('flow_suspension_token', 'string', [], []) || '';
    const q = d.ccall('flow_run_hosted', 'number', ['string', 'string', 'string'], [x.ir, ex.input, '/rec_' + name]);
    const recOut = q ? d.UTF8ToString(q) : null; if (q) d._free(q);
    const tok2 = q ? '' : d.ccall('flow_suspension_token', 'string', [], []) || '';
    for (const c of ex.recorded.calls)
      check(`example ${name}: recorded ${c.tool} is used`,
            served.has(Recorded.keyOf(c.tool, c.model_id, c.output_type, c.args)), true);
    check(`example ${name}: a recorded answer differs from the stub default`,
          ex.recorded.calls.some(c => Recorded.canon(c.output) !== Recorded.canon(stub[c.tool])), true);
    check(`example ${name}: Flow accepts the recorded answers`,
          recOut !== null || (tok2 !== '' && tok2 !== before2), true);
    const returns = (JSON.parse(x.ir).flows[0] || {}).output;   /* a flow that returns the answer */
    if (out !== null && recOut !== null && ex.recorded.calls.some(c => c.output_type === returns))
      check(`example ${name}: output is the recorded answer, not the empty default`, recOut !== out, true);
  }
  globalThis.flowdServeTool = undefined;

  const e = compile('flow choose([int]) -> [int] {\n  it | select nope\n}\n');
  check('bad program reports E124', /E124/.test(e.err || ''), true);

  /* The JS-backed host (stages A + B): flow_tool_defaults gives a tool's
   * type-directed default, and flow_run_hosted lets globalThis.flowdServeTool
   * override it — so an edited model output drives the flow. */
  const hosted = (ir, inp) => {
    const p = d.ccall('flow_run_hosted', 'number', ['string', 'string', 'string'], [ir, inp, '']);
    if (!p) return { err: d.ccall('flow_run_error', 'string', [], []) };
    const out = d.UTF8ToString(p); d._free(p); return { out };
  };
  const h = compile(
    'type R = { score: int, flagged: bool }\n' +
    'tool risk_check(amount: int) -> R\n  effect model("risk-v1")\n' +
    'flow triage(int) -> int {\n  r = risk_check(it)\n' +
    '  if r.flagged then 3 else if r.score > 700 then 2 else 1\n}\n');
  if (h.err) { console.log('compile failed:\n' + h.err); process.exit(1); }

  const dp = d.ccall('flow_tool_defaults', 'number', ['string'], [h.ir]);
  const defaults = JSON.parse(d.UTF8ToString(dp)); d._free(dp);
  check('flow_tool_defaults(risk_check)',
        JSON.stringify(defaults.risk_check), '{"score":0,"flagged":false}');

  globalThis.flowdServeTool = () => null;                    // decline -> stub default
  check('hosted == stub when declining', hosted(h.ir, '750').out, '1');
  globalThis.flowdServeTool = (name) =>
    name === 'risk_check' ? '{"score":0,"flagged":true}' : null;
  check('edited model output drives the flow', hosted(h.ir, '750').out, '3');

  // A wrong-typed card output is caught by the runtime (the type backstop the
  // playground surfaces in the output panel), not silently accepted.
  globalThis.flowdServeTool = () => '{"score":"oops","flagged":false}';
  check('runtime rejects a wrong-typed tool output (R155)',
        /R155/.test(hosted(h.ir, '750').err || ''), true);

  // Stage C: model-versioned replay re-invokes the model with the edited card
  // and restores everything else from the recorded trace.
  globalThis.flowdServeTool = () => null;                    // baseline: default model
  d._free(d.ccall('flow_run_hosted', 'number', ['string', 'string', 'string'], [h.ir, '750', '/base']));
  const baseExec = '/base/triage/' + d.FS.readdir('/base/triage').find(n => n.startsWith('exec_'));
  globalThis.flowdServeTool = () => '{"score":0,"flagged":true}';   // a different answer
  const rp = d.ccall('flow_replay_hosted', 'number',
                     ['string', 'string', 'string', 'string', 'string'],
                     [h.ir, 'triage', baseExec, '/rep', 'risk-v1']);
  check('replay re-invokes the model with the edit', rp ? d.UTF8ToString(rp) : null, '3');
  if (rp) d._free(rp);

  // Stage D: a flow that calls await_human_approval suspends with a token;
  // resume injects a decision of the suspending tool's type and completes,
  // while a wrong-typed decision is rejected (R155).
  globalThis.flowdServeTool = () => null;
  const g = compile(
    'type Approval = { approver: string, ok: bool }\n' +
    'tool await_human_approval(prompt: string) -> Approval\n  effect mutation\n' +
    'flow gate(string) -> Approval {\n  await_human_approval(it)\n}\n');
  if (g.err) { console.log('gate compile failed:\n' + g.err); process.exit(1); }
  const resume = (ir, token, decision, dir) => {
    const p = d.ccall('flow_resume_hosted', 'number',
                      ['string', 'string', 'string', 'string'], [ir, token, decision, dir]);
    if (!p) return { err: d.ccall('flow_run_error', 'string', [], []) };
    const o = d.UTF8ToString(p); d._free(p); return { out: o };
  };
  d._free(d.ccall('flow_run_hosted', 'number', ['string', 'string', 'string'], [g.ir, '"approve?"', '/g']));
  const tok = d.ccall('flow_suspension_token', 'string', [], []);
  // The token is an opaque id (flow/execution/suspension), not a path.
  check('flow suspends with a token', /^gate\/exec_\w+\/\w+$/.test(tok), true);
  check('resume injects the human decision',
        resume(g.ir, tok, '{"approver":"ops","ok":true}', '/g').out, '{"approver":"ops","ok":true}');
  check('a token resumes once (R159)',
        /R159/.test(resume(g.ir, tok, '{"approver":"ops","ok":true}', '/g').err || ''), true);
  check('a made-up token opens nothing (R155)',
        /R155/.test(resume(g.ir, '/g/gate/x/suspensions/y.json', '{"approver":"ops","ok":true}', '/g').err || ''), true);
  // wrong-typed decision is rejected — re-suspend a fresh run (the token above was consumed).
  d._free(d.ccall('flow_run_hosted', 'number', ['string', 'string', 'string'], [g.ir, '"approve?"', '/g2']));
  const tok2 = d.ccall('flow_suspension_token', 'string', [], []);
  check('resume rejects a wrong-typed decision (R155)',
        /R155/.test(resume(g.ir, tok2, '{"approver":"ops","ok":"yes"}', '/g2').err || ''), true);
  // The token-threading fix (flowd_resume): a resumed run that suspends AGAIN
  // hands back the next token — the chain extends — instead of erroring.
  const g2 = compile(
    'type Approval = { approver: string, ok: bool }\n' +
    'tool await_human_approval(prompt: string) -> Approval\n  effect mutation\n' +
    'flow gate2(string) -> Approval {\n  a = await_human_approval(it)\n  b = await_human_approval(it)\n  b\n}\n');
  if (g2.err) { console.log('gate2 compile failed:\n' + g2.err); process.exit(1); }
  d._free(d.ccall('flow_run_hosted', 'number', ['string', 'string', 'string'], [g2.ir, '"go"', '/g3']));
  resume(g2.ir, d.ccall('flow_suspension_token', 'string', [], []), '{"approver":"a","ok":true}', '/g3');
  check('a re-suspending resume surfaces the next token (chain extends)',
        /^gate2\/exec_\w+_resumed\/\w+$/.test(d.ccall('flow_suspension_token', 'string', [], [])), true);
  globalThis.flowdServeTool = undefined;

  /* Money (web/vendor/money.js, @pwngh/money 0.3.0 vendored with its hash in
   * web/vendor/PIN): the file matches its pin, its embedded vectors pass, and the
   * cost line sums every call before it rounds once. */
  const crypto = require('crypto');
  const vendored = fs.readFileSync(path.join(__dirname, 'vendor/money.js'));
  const pin = (fs.readFileSync(path.join(__dirname, 'vendor/PIN'), 'utf8').match(/^sha256: (\w+)$/m) || [])[1];
  check('vendor/money.js matches its PIN', crypto.createHash('sha256').update(vendored).digest('hex'), pin);
  const money = await import(require('url').pathToFileURL(path.join(__dirname, 'vendor/money.js')).href);
  check('money selfTest() is empty', JSON.stringify(money.selfTest()), '[]');
  const { estimateCost } = require('./lib/cost.js');
  const table = { currency: 'USD', per_tokens: 1000000, models: { m: { input_tokens: 100, output_tokens: 500 } } };
  const call = n => ({ model: 'm', usage: { input_tokens: n, output_tokens: 0 } });
  check('two 0.4 cent calls cost 1 cent: summed, then rounded once',
        String(estimateCost([call(4000), call(4000)], table, money).minor), '1');
  check('a 0.5 cent tie rounds half-even to 0', String(estimateCost([call(5000)], table, money).minor), '0');
  check('a 1.5 cent tie rounds half-even to 2', String(estimateCost([call(15000)], table, money).minor), '2');
  check('the cost reads as money', estimateCost([call(123450000)], table, money).text, '123.45 USD');
  check('a category without a price makes the cost unknown',
        estimateCost([{ model: 'm', usage: { input_tokens: 1, cache_read_input_tokens: 5 } }], table, money).known, false);
  check('a call without usage makes the cost unknown', estimateCost([{ model: 'm' }], table, money).known, false);
  check('usage with no integer count makes the cost unknown',
        estimateCost([{ model: 'm', usage: { service_tier: 'standard' } }], table, money).known, false);
  check('zero usage on an unpriced model is a known zero',
        String(estimateCost([{ model: 'x', usage: { input_tokens: 0 } }], table, money).minor), '0');
  check('a reported zero is a known cost', String(estimateCost([{ model: 'm', usage: { input_tokens: 0 } }], table, money).minor), '0');
  check('a model without prices makes the cost unknown',
        estimateCost([{ model: 'x', usage: { input_tokens: 1 } }], table, money).known, false);

  /* The session viewer (web/lib/session.js) reads the synthetic sample the way
   * Python's reader and chain derivation do: the same status, chains, rounds,
   * tool calls with their results, and side requests as
   * conformance/sessions/hr-assistant.expected.json, written by Python
   * (scripts/make_session_sample.py). A lost event breaks the seal. */
  const Session = require('./lib/session.js');
  check('web/sessions.js matches web/samples/ (run web/build.sh)',
        fs.readFileSync(path.join(__dirname, 'sessions.js'), 'utf8') ===
          require('./gen_examples.js').generateSessions(), true);
  const exp = JSON.parse(fs.readFileSync(path.join(ROOT, 'conformance/sessions/hr-assistant.expected.json'), 'utf8'));
  const sample = require('./sessions.js').samples['hr-assistant'];
  check('the sample is sealed with the key the expected file names', sample.key_hex, exp.key_hex);
  const sess = await Session.readSession(sample.text, Session.fromHex(sample.key_hex));
  const der = Session.derive(sess);
  const got = { key_hex: exp.key_hex, status: sess.status, reasons: sess.reasons, events: sess.events.length, side: der.side,
    chains: der.chains.map(c => ({ first_n: c.first_n, prompt_id: c.prompt_id, request_class: c.request_class,
      model: c.model, status: c.status, reasons: c.reasons,
      rounds: c.rounds.map(r => ({ request_n: r.request_n, response_n: r.response_n, ok: r.ok, attempts: r.attempts })),
      tool_calls: c.tool_calls.map(t => ({ id: t.id, name: t.name, input: t.input, round: t.round,
        answered: t.answered, result: t.result, is_error: t.is_error })) })) };
  check('session sample: reader and chains match Python', Session.canon(got) === Session.canon(exp), true);
  const dropped = sample.text.split('\n').filter(l => !/"n":3,/.test(l) || !l.includes('"t":"event"')).join('\n');
  check('session sample: a lost interior event makes it invalid',
        (await Session.readSession(dropped, Session.fromHex(sample.key_hex))).status, 'invalid');

  /* Tool labels (web/lib/labels.js) on the shared cases in conformance/labels/,
   * with the rule file Python uses. */
  const Labels = require('./lib/labels.js');
  const rules = JSON.parse(fs.readFileSync(path.join(ROOT, 'bindings/python/flowd/session/label_rules.json'), 'utf8'));
  const labelDir = path.join(ROOT, 'conformance/labels');
  for (const f of fs.readdirSync(labelDir).filter(f => f.endsWith('.json')).sort()) {
    const set = JSON.parse(fs.readFileSync(path.join(labelDir, f), 'utf8'));
    check(`labels ${f}: written for these rules`, set.rules_version, rules.version);
    let wrong = [];
    for (const c of set.cases) {
      const got = await Labels.labelTool(c.tool, rules, c.user, Session.canon);
      if (got.label !== c.want.label || got.source !== c.want.source) wrong.push(c.tool.name);
    }
    check(`labels ${f}: ${set.cases.length} cases match`, wrong.join(', '), '');
  }

  /* The release check report preview (web/lib/report.js) fills the template
   * report.py fills and gives, for the synthetic sample, exactly the Markdown
   * Python wrote to conformance/report/sample.md. */
  const Report = require('./lib/report.js');
  const reportTemplate = fs.readFileSync(path.join(ROOT, 'bindings/python/flowd/check/report_template.md'), 'utf8');
  const reportSample = JSON.parse(fs.readFileSync(path.join(ROOT, 'conformance/report/sample.json'), 'utf8'));
  const verdict = Report.decide(Report.bySession(reportSample), reportSample);
  check('report preview: the sample renders as Python renders it',
        Report.renderMarkdown(reportTemplate, verdict, reportSample) ===
          fs.readFileSync(path.join(ROOT, 'conformance/report/sample.md'), 'utf8'), true);
  /* Python's format(x, 'g'), on values that catch rounding and exponent slips. */
  for (const [x, want] of [["123456.5", "123456"], ["123457.5", "123458"], ["1234567.5", "1.23457e+06"], ["0.0001", "0.0001"], ["1e-05", "1e-05"], ["99.95", "99.95"], ["1.248075e-308", "1.24807e-308"], ["5e-324", "4.94066e-324"]])
    check(`report preview: format(${x}, 'g')`, Report.pyG(Number(x)), want);
  check('report preview: the sample verdict', verdict.verdict + ' ' + verdict.reason, 'failed regressions_above_threshold');

  process.exit(fails ? 1 : 0);
})();
