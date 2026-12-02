/* web/lib/report.js — a preview of the release check's report, in the browser.
 *
 * A port of Python's flowd/check/verdict.py (decide) and flowd/check/report.py
 * (fields, render_markdown). The template is not copied: the build reads
 * bindings/python/flowd/check/report_template.md, the file report.py fills,
 * into web/sessions.js. verify.js renders conformance/report/sample.json and
 * compares it with conformance/report/sample.md, which Python wrote.
 *
 * The report holds counts and reason codes only, never a payload.
 */
(function (root) {
  const STATUSES = ['stable', 'mixed', 'diverged', 'stopped'];
  const SETS = ['current A', 'current B', 'candidate'];
  const COVERAGE = 0.9;
  const MARGINS = { extra: 3, factor: 1.5 };

  /* bySession: { id: { set: status } }, for every session replayed. */
  function decide(bySession, { eligible, capped, tools_called = 0, margins = MARGINS }) {
    const counts = Object.fromEntries(SETS.map(s => [s, Object.fromEntries(STATUSES.map(st => [st, 0]))]));
    const all = Object.values(bySession);
    for (const b of all) for (const s of SETS) counts[s][b[s] || 'stopped'] += 1;
    const cohort = all.filter(b => SETS.every(s => (b[s] || 'stopped') !== 'stopped'));
    const regression = (a, other) => a === 'stable' && (other === 'mixed' || other === 'diverged');
    const score = cohort.filter(b => regression(b['current A'], b.candidate)).length;
    const allowance = cohort.filter(b => regression(b['current A'], b['current B'])).length;
    const threshold = Math.max(allowance + margins.extra, margins.factor * allowance);
    const result = (verdict, reason) => ({
      verdict, reason, eligible, replayed: all.length, cohort: cohort.length, score, allowance, threshold,
      counts, capped, tools_called, extra: margins.extra, factor: margins.factor,
    });
    if (eligible === 0) return result('inconclusive', 'no_eligible_sessions');
    if (capped) return result('inconclusive', 'cap_stop');
    if (cohort.length < Math.ceil(COVERAGE * eligible)) return result('inconclusive', 'coverage_below_threshold');
    if (tools_called) return result('failed', 'tool_called_during_replay');
    if (score <= allowance) return result('passed', 'within_allowance');
    if (score > threshold) return result('failed', 'regressions_above_threshold');
    return result('inconclusive', 'regressions_between_allowance_and_threshold');
  }

  /* Python's format(x, 'g'): six significant digits, rounded half to even on
   * the double's exact decimal value, trailing zeros dropped, exponent form
   * below 1e-4 or from 1e6. */
  function pyG(x) {
    if (x === 0) return '0';
    if (!Number.isFinite(x)) return Number.isNaN(x) ? 'nan' : (x > 0 ? 'inf' : '-inf');
    const sign = x < 0 ? '-' : '';
    const abs = Math.abs(x);
    /* The double's exact decimal value: mantissa x 2^e, so mantissa x 5^-e x 10^e. */
    const view = new DataView(new ArrayBuffer(8));
    view.setFloat64(0, abs);
    const bits = view.getBigUint64(0), biased = Number((bits >> 52n) & 0x7ffn);
    let mant = bits & ((1n << 52n) - 1n), e2 = biased - 1075;
    if (biased === 0) e2 = -1074; else mant |= 1n << 52n;
    const whole = e2 >= 0 ? (mant << BigInt(e2)).toString() : (mant * 5n ** BigInt(-e2)).toString();
    const point = e2 >= 0 ? whole.length : whole.length + e2;    /* digits before the decimal point */
    const lead = whole.search(/[1-9]/);
    const digits = whole.slice(lead);
    let exp = point - lead - 1;                                  /* abs = d.ddd x 10^exp */
    let kept = digits.slice(0, 6).padEnd(6, '0');
    const rest = digits.slice(6);
    const up = /^[6-9]/.test(rest) || (/^5/.test(rest) && (/[1-9]/.test(rest.slice(1)) || Number(kept[5]) % 2 === 1));
    if (up) {
      kept = String(Number(kept) + 1);
      if (kept.length > 6) { kept = kept.slice(0, 6); exp += 1; }
    }
    const trimmed = kept.replace(/0+$/, '') || '0';
    if (exp < -4 || exp >= 6)
      return sign + trimmed[0] + (trimmed.length > 1 ? '.' + trimmed.slice(1) : '') +
        'e' + (exp < 0 ? '-' : '+') + String(Math.abs(exp)).padStart(2, '0');
    if (exp < 0) return sign + '0.' + '0'.repeat(-exp - 1) + trimmed;
    const int = trimmed.slice(0, exp + 1).padEnd(exp + 1, '0'), frac = trimmed.slice(exp + 1);
    return sign + int + (frac ? '.' + frac : '');
  }
  const number = x => Number.isInteger(x) ? BigInt(x).toString() : pyG(x);   /* str(int(x)) */
  const share = (part, whole) => whole ? pyG(Math.floor(1000 * part / whole) / 10) + '%' : '0%';

  const MODEL = /^[A-Za-z0-9._:/@-]{1,100}$/;
  function candidateLabel(model) {
    if (model === null || model === undefined) return 'a changed system prompt';
    return typeof model === 'string' && MODEL.test(model) ? 'model `' + model + '`' : 'a model with an unusual name';
  }

  function fields(v, { sha, model }) {
    if (!/^[0-9a-f]{7,64}$/.test(sha)) throw new Error('the tested commit must be a hex SHA');
    const out = {
      verdict: v.verdict, reason: v.reason, sha, candidate: candidateLabel(model),
      eligible: String(v.eligible), replayed: String(v.replayed), unreplayable: String(v.eligible - v.replayed),
      cohort: String(v.cohort), coverage: share(v.cohort, v.eligible),
      score: String(v.score), allowance: String(v.allowance), threshold: number(v.threshold),
      extra: String(v.extra), factor: number(v.factor), tools_called: String(v.tools_called),
    };
    for (const [prefix, name] of [['a', 'current A'], ['b', 'current B'], ['c', 'candidate']])
      for (const [status, n] of Object.entries(v.counts[name])) out[prefix + '_' + status] = String(n);
    return out;
  }

  function renderMarkdown(template, v, opts) {
    const values = fields(v, opts);
    return template.replace(/\{\{(\w+)\}\}/g, (_, k) => {
      if (!(k in values)) throw new Error('the template names an unknown field: ' + k);
      return values[k];
    });
  }

  /* A sample's groups ({ sessions, set: status }) as { id: { set: status } }. */
  function bySession(sample) {
    const out = {};
    sample.groups.forEach((g, i) => {
      for (let k = 0; k < g.sessions; k++) out[`g${i}-${k}`] = Object.fromEntries(SETS.map(s => [s, g[s]]));
    });
    return out;
  }

  /* Just enough Markdown for the report: a heading, paragraphs, tables, **bold**
   * and `code`. Everything is escaped first. */
  function markdownToHtml(md) {
    const esc = s => s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    const inline = s => esc(s).replace(/`([^`]*)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
    const cells = line => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
    let html = '';
    for (const block of md.trim().split(/\n\s*\n/)) {
      const lines = block.split('\n');
      if (/^#\s/.test(lines[0])) html += '<h3>' + inline(lines[0].replace(/^#\s+/, '')) + '</h3>';
      else if (lines[0].startsWith('|') && lines.length > 1 && /^\|[\s|:-]+\|$/.test(lines[1].trim())) {
        html += '<table><thead><tr>' + cells(lines[0]).map(c => '<th>' + inline(c) + '</th>').join('') + '</tr></thead><tbody>' +
          lines.slice(2).map(l => '<tr>' + cells(l).map(c => '<td>' + inline(c) + '</td>').join('') + '</tr>').join('') +
          '</tbody></table>';
      } else html += '<p>' + inline(lines.join(' ')) + '</p>';
    }
    return html;
  }

  const api = { decide, fields, renderMarkdown, bySession, markdownToHtml, pyG };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.FlowReport = api;
})(this);
