/* web/lib/session.js — read a flow-session(5) file in the browser.
 *
 * A port of Python's flowd.session reader (seal checking) and chains
 * (derivation), for the playground's session viewer. It must report what
 * Python reports: web/verify.js compares both on
 * conformance/sessions/hr-assistant.expected.json. Nothing leaves the page.
 *
 *   readSession(text, keyBytes | null) -> Promise<session>
 *   derive(session) -> { chains, side }
 *
 * Without the install key the hash chain cannot be recomputed: the session's
 * `chainChecked` is false and a seal is reported as "sealed, chain not
 * checked". The structure, numbering and stored content hashes are still
 * checked.
 */
(function (root) {
  const subtle = (globalThis.crypto || {}).subtle;
  const enc = new TextEncoder();
  const hex = buf => [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, '0')).join('');
  const fromHex = s => (typeof s === 'string' && /^[0-9a-f]{64}$/i.test(s))
    ? Uint8Array.from(s.match(/../g), h => parseInt(h, 16)) : null;
  const lower = s => typeof s === 'string' ? s.toLowerCase() : s;

  /* RFC 8785: sorted keys (UTF-16 order), ECMAScript number and string forms.
   * A number JSON cannot hold (1e400 parses to Infinity) throws, as in Python. */
  function canon(v) {
    if (typeof v === 'number' && !Number.isFinite(v)) throw new Error('a number JSON cannot hold');
    if (Array.isArray(v)) return '[' + v.map(canon).join(',') + ']';
    if (v && typeof v === 'object')
      return '{' + Object.keys(v).sort().map(k => JSON.stringify(k) + ':' + canon(v[k])).join(',') + '}';
    return JSON.stringify(v);
  }
  const same = (a, b) => canon(a) === canon(b);
  const isInt = v => Number.isInteger(v);

  async function hmacLink(key, prev, n, e) {
    const k = await subtle.importKey('raw', key, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
    const msg = new Uint8Array(32 + 8 + 32);
    msg.set(prev, 0);
    new DataView(msg.buffer).setBigUint64(32, BigInt(n), false);
    msg.set(e, 40);
    return new Uint8Array(await subtle.sign('HMAC', k, msg));
  }
  const sha256 = async s => hex(await subtle.digest('SHA-256', enc.encode(s)));

  const EVENT_FIELDS = ['n', 'event_hmac', 'chain_hmac', 'kind', 'prompt_id', 'request_class',
                        'agent_id', 'content', 'redacted', 'content_sha256'];

  async function readSession(text, key) {
    const lines = text.split('\n');
    const torn = lines.pop() !== '';
    const s = { header: {}, events: [], gaps: [], seal: null, status: 'incomplete', reasons: [],
                chainChecked: !!key };
    if (!lines.length) { s.reasons.push('no complete header: the writer stopped at once'); return s; }
    let header = null;
    try { header = JSON.parse(lines[0]); } catch (_) {}
    if (!header || typeof header !== 'object' || header.t !== 'header' || header.format !== 'flow-session')
      throw new Error('not a flow-session file');
    if (header.version !== 1) throw new Error(`flow-session version ${JSON.stringify(header.version)}; this reader reads 1`);
    s.header = header;
    const bad = s.reasons;
    lines.slice(1).forEach((raw, i) => {
      const number = i + 2;
      let rec = null;
      try { rec = JSON.parse(raw); } catch (_) {}
      if (!rec || typeof rec !== 'object' || Array.isArray(rec)) { bad.push(`line ${number} is not a JSON object`); return; }
      if (s.seal) { bad.push(`line ${number} follows the seal`); return; }
      if (rec.t === 'event') s.events.push(rec);
      else if (rec.t === 'gap') { s.gaps.push(rec); bad.push(`line ${number} records lost events`); }
      else if (rec.t === 'seal') s.seal = rec;
      else bad.push(`line ${number} has unknown record type ${JSON.stringify(rec.t)}`);
    });
    if (torn && s.seal) bad.push('the file continues past the seal');

    let h = new Uint8Array(32), broke = false;
    for (let i = 1; i <= s.events.length; i++) {
      const ev = s.events[i - 1], n = ev.n, e = fromHex(ev.event_hmac), stored = fromHex(ev.chain_hmac);
      if (!isInt(n) || n !== i) { bad.push(isInt(n) && n > i ? `event ${i} is missing` : `event numbered ${JSON.stringify(n)} is out of order`); broke = true; break; }
      if (!e || !stored) { bad.push(`event ${n} has no valid hashes`); broke = true; break; }
      const missing = EVENT_FIELDS.filter(f => !(f in ev));
      if (missing.length || !['request', 'response'].includes(ev.kind)) {
        bad.push(`event ${n} lacks ${missing.join(', ') || 'a valid kind'}`); broke = true; break;
      }
      if (key) {
        h = await hmacLink(key, h, n, e);
        if (hex(h) !== lower(ev.chain_hmac)) { bad.push(`event ${n} does not chain`); broke = true; break; }
      }
      let canonical = null;
      try { canonical = canon(ev.content); } catch (_) {}
      if (canonical === null || await sha256(canonical) !== lower(ev.content_sha256)) {
        bad.push(`event ${n} changed after it was written`); broke = true; break;
      }
    }
    if (!broke && s.seal) {
      const count = s.seal.count, last = fromHex(s.seal.last_hash);
      if (!isInt(count) || count !== s.events.length)
        bad.push(`the seal counts ${JSON.stringify(count)} events; the file holds ${s.events.length}`);
      else if (!last || (key ? hex(h) : lower((s.events[count - 1] || {}).chain_hmac) || hex(new Uint8Array(32)))
                         !== lower(s.seal.last_hash))
        bad.push("the seal's hash does not match the events");   /* without the key: against the last stored hash */
    }
    if (bad.length) s.status = 'invalid';
    else if (s.seal) s.status = 'sealed';
    else { s.status = 'incomplete'; bad.push('no seal: the session is open or the gateway stopped before sealing it'); }
    return s;
  }

  /* ---- chains: a port of flowd/session/chains.py, rule version 1 ---- */
  const MEDIA = new Set(['image', 'document', 'file', 'container_upload']);
  const SIDE_FIELDS = new Set(['messages', 'metadata', 'stream', 'cache_control']);
  const SERVER_TOOL_TYPES = ['web_search_', 'web_fetch_', 'code_execution_', 'advisor_', 'tool_search_tool_', 'mcp_toolset'];
  const CLIENT_TOOL_TYPES = ['custom', 'bash_', 'text_editor_', 'memory_', 'computer_', 'browser_toolset_'];
  const SERVER_BLOCKS = new Set(['server_tool_use', 'mcp_tool_use', 'mcp_tool_result', 'mcp_tool_listing']);
  const isObj = v => !!v && typeof v === 'object' && !Array.isArray(v);
  /* Python truthiness, and `for x in (v or [])`, as the reference implementation uses them. */
  const truthy = v => !!v && !(Array.isArray(v) && !v.length) && !(isObj(v) && !Object.keys(v).length);
  const items = v => {
    if (!truthy(v)) return [];
    if (Array.isArray(v)) return v;
    if (isObj(v)) return Object.keys(v);
    if (typeof v === 'string') return [...v];
    throw new TypeError(`${typeof v} is not iterable`);   /* Python raises here too */
  };

  function serverToolReasons(body, answer) {
    const reasons = [];
    if (isObj(body)) {
      if (truthy(body.mcp_servers)) reasons.push('uses the MCP connector (mcp_servers)');
      for (const tool of items(body.tools)) {
        const kind = isObj(tool) ? tool.type : undefined;
        if (kind === undefined || kind === null) continue;
        if (SERVER_TOOL_TYPES.some(p => kind.startsWith(p))) reasons.push(`declares server tool ${kind}`);
        else if (!CLIENT_TOOL_TYPES.some(p => kind.startsWith(p))) reasons.push(`declares unknown tool type ${kind}`);
      }
    }
    if (isObj(answer))
      for (const b of items(answer.content)) {
        const kind = isObj(b) ? b.type : undefined;
        if (typeof kind === 'string' && (SERVER_BLOCKS.has(kind) || (kind.endsWith('_tool_result') && kind !== 'tool_result')))
          reasons.push(`answer has a ${kind} block`);
      }
    return reasons;
  }

  const strip = d => isObj(d) ? Object.fromEntries(Object.entries(d).filter(([k]) => k !== 'cache_control')) : d;
  function blocks(content) {
    if (!Array.isArray(content)) return content;
    return content.map(b => {
      b = strip(b);
      if (isObj(b) && b.type === 'tool_result' && Array.isArray(b.content)) b = { ...b, content: b.content.map(strip) };
      return b;
    });
  }
  const normalizeMessages = messages => messages.map(m => {
    m = strip(m);
    return isObj(m) && 'content' in m ? { ...m, content: blocks(m.content) } : m;
  });
  function context(body) {
    const ctx = Object.fromEntries(Object.entries(body).filter(([k]) => !SIDE_FIELDS.has(k)));
    if (Array.isArray(ctx.system)) ctx.system = ctx.system.map(strip);
    if (Array.isArray(ctx.tools)) ctx.tools = ctx.tools.map(strip);
    return ctx;
  }
  function isStart(messages) {
    if (messages.length !== 1 || !isObj(messages[0]) || messages[0].role !== 'user') return false;
    const c = messages[0].content;
    if (typeof c === 'string') return true;
    return Array.isArray(c) && c.length > 0 && c.every(b => isObj(b) && b.type === 'text');
  }
  function mediaInBlocks(content) {
    if (!Array.isArray(content)) return null;
    for (const b of content) {
      if (!isObj(b)) continue;
      if (MEDIA.has(b.type)) return b.type;
      if (b.type === 'tool_result') { const f = mediaInBlocks(b.content); if (f) return f; }
    }
    return null;
  }
  function media(body, answer) {
    for (const m of items(body.messages)) { const f = mediaInBlocks(isObj(m) ? m.content : null); if (f) return f; }
    return mediaInBlocks(body.system) || mediaInBlocks((answer || {}).content);
  }
  const toolIds = content => new Set(Array.isArray(content)
    ? content.filter(b => isObj(b) && b.type === 'tool_use' && typeof b.id === 'string').map(b => b.id) : []);
  const headerOf = (content, name) => {
    for (const h of items(content.headers)) if (Array.isArray(h) && h.length === 2 && h[0] === name) return h[1];
    return null;
  };

  function makeChain(first_n, prompt_id, request_class, agent_id, model, user) {
    const c = { first_n, prompt_id, request_class, agent_id, model, user, rounds: [], tool_calls: [],
                status: 'eligible', reasons: [], _rejected: [], _ineligible: [], _messages: [], _context: {} };
    c.reject = r => { if (!c._rejected.includes(r)) c._rejected.push(r); };
    c.disqualify = r => { if (!c._ineligible.includes(r)) c._ineligible.push(r); };
    c.lastAnswerMessage = () => {
      const a = c.rounds[c.rounds.length - 1].answer;
      return a == null ? null : normalizeMessages([{ role: 'assistant', content: a.content }])[0];
    };
    return c;
  }
  const ended = c => { const last = c.rounds[c.rounds.length - 1];
    return last.ok && !c.tool_calls.some(t => t.round === c.rounds.length - 1); };

  function derive(session) {
    const requests = session.events.filter(e => e.kind === 'request');
    const responses = new Map();
    for (const e of session.events) if (e.kind === 'response') responses.set(e.content.request_n, e);
    const chains = [], side = [], failed = new Set();

    for (const ev of requests) {
      const n = ev.n, content = ev.content;
      const body = (content.body || {}).json;
      const path = (content.path || '').split('?')[0];
      if (content.method !== 'POST' || path !== '/v1/messages' || !isObj(body) || !Array.isArray(body.messages)) {
        side.push(n); continue;
      }
      const resp = responses.get(n);
      const answer = resp ? resp.content.message : null;
      const ok = !!(resp && resp.content.ok);
      const messages = normalizeMessages(body.messages);
      const whole = canon(body);
      const requestClass = ev.request_class;
      if (requestClass === 'auxiliary') { side.push(n); continue; }
      const compacted = requestClass === 'compaction' || headerOf(content, 'x-claude-code-context-compacted') !== null;

      const check = c => {
        for (const r of serverToolReasons(body, answer)) c.reject(r);
        const m = media(body, answer);
        if (m) c.reject(`has ${m} content; only text is accepted`);
        if (failed.has(whole)) c.disqualify('ambiguous: a request identical to a failed attempt (a retry or a new call)');
        if (compacted) c.disqualify('compaction');
        const ctx = context(body);
        if (('model' in ctx) !== ('model' in c._context) || !same(ctx.model, c._context.model))
          c.disqualify('the model changed within the chain');
        const keys = [...new Set([...Object.keys(ctx), ...Object.keys(c._context)])].filter(k => k !== 'model');
        const changed = keys.filter(k => (k in ctx) !== (k in c._context) || !same(ctx[k], c._context[k])).sort();
        if (changed.length) c.disqualify('settings changed: ' + changed.join(', '));
      };
      const setRound = (c, i) => {
        const r = { request_n: n, response_n: resp ? resp.n : null, body, answer, ok, attempts: [] };
        if (i < c.rounds.length) { r.attempts = [...c.rounds[i].attempts, c.rounds[i].request_n]; c.rounds[i] = r; }
        else c.rounds.push(r);
        c._messages = messages;
        c.tool_calls = c.tool_calls.filter(t => t.round !== i);
        if (ok)
          for (const b of items((answer || {}).content))
            if (isObj(b) && b.type === 'tool_use')
              c.tool_calls.push({ id: b.id, name: b.name, input: b.input, round: i, result: null, is_error: null, answered: false });
      };
      const done = () => { if (!ok) failed.add(whole); };
      const sameFirst = chains.filter(c => messages.length && same(c._messages[0], messages[0]));
      const replaced = () => {
        if (!compacted) return;
        const mine = chains.filter(c => c.prompt_id && !ended(c) && c.prompt_id === ev.prompt_id && c.agent_id === ev.agent_id);
        if (mine.length === 1) mine[0].disqualify('compaction');
      };

      if (isStart(messages) && requestClass !== 'compaction') {
        replaced();
        const meta = isObj(body.metadata) ? body.metadata : {};
        const c = makeChain(n, ev.prompt_id, requestClass, ev.agent_id, body.model, meta.user_id);
        c._context = context(body);
        chains.push(c);
        check(c); setRound(c, 0); done();
        continue;
      }

      const prefixed = sameFirst.filter(c => c._messages.length <= messages.length &&
                                             same(messages.slice(0, c._messages.length), c._messages));
      const repeats = prefixed.filter(c => c._messages.length === messages.length);
      const extends_ = prefixed.filter(c => c._messages.length < messages.length &&
                                            same(messages[c._messages.length], c.lastAnswerMessage()));
      if (repeats.length) {
        const c = repeats[repeats.length - 1];
        check(c);
        if (c.rounds[c.rounds.length - 1].ok) c.disqualify('ambiguous: the same request was sent again after a complete answer');
        if (canon(c.rounds[c.rounds.length - 1].body) === whole) setRound(c, c.rounds.length - 1);
        else c.disqualify('ambiguous: the same messages were sent again with a different body');
        done(); continue;
      }
      const open = extends_.filter(c => !ended(c));
      if (open.length > 1) {
        for (const c of open) c.disqualify('ambiguous: a continuation matches more than one chain');
        side.push(n); done(); continue;
      }
      if (open.length) { extend(open[0], messages, check, setRound); done(); continue; }

      const echoed = new Set();
      for (const m of messages) if (isObj(m) && m.role === 'assistant') for (const id of toolIds(m.content)) echoed.add(id);
      const byIds = chains.filter(c => c.tool_calls.some(t => typeof t.id === 'string' && echoed.has(t.id)));
      const pick = [extends_, prefixed, sameFirst, byIds].find(l => l.length);
      const origin = byIds.length === 1 ? byIds[0] : (pick ? pick[pick.length - 1] : null);
      if (!origin || ended(origin)) {
        if (!origin) replaced();
        side.push(n);
      } else {
        check(origin);
        if (compacted) { /* check() gave the reason */ }
        else if (messages.length < origin._messages.length) origin.disqualify('compaction: the history shrank');
        else if (prefixed.length) origin.disqualify('edited history: the answer sent back differs from the one received');
        else origin.disqualify('edited history: an earlier message changed');
      }
      done();
    }
    for (const c of chains) finish(c, session);
    return { chains, side };
  }

  function extend(c, messages, check, setRound) {
    const last = c.rounds[c.rounds.length - 1];
    const calls = c.tool_calls.filter(t => t.round === c.rounds.length - 1);
    if (!last.ok) c.disqualify('edited history: it continues from an answer that did not complete');
    const rest = messages.slice(c._messages.length + 1);
    if (rest.length > 1) c.disqualify('inserted content: an extra message after the answer');
    if (rest.length) {
      const m = rest[0];
      let bl = isObj(m) && m.role === 'user' ? m.content : null;
      if (!Array.isArray(bl)) { c.disqualify('inserted content: the message after the answer holds no tool results'); bl = []; }
      const byId = new Map();
      for (const b of bl) {
        if (isObj(b) && b.type === 'tool_result') byId.set(b.tool_use_id, b);
        else c.disqualify('inserted content: text beside the tool results');
      }
      for (const t of calls) {
        if (byId.has(t.id)) {
          const b = byId.get(t.id); byId.delete(t.id);
          t.answered = true; t.result = b.content === undefined ? null : b.content; t.is_error = !!b.is_error;
        }
      }
      if (byId.size) c.disqualify('a tool_result answers no tool_use');
    }
    check(c);
    setRound(c, c.rounds.length);
  }

  function finish(c, session) {
    const last = c.rounds[c.rounds.length - 1], incomplete = [];
    if (!last.ok) incomplete.push('the last answer did not complete');
    else if (c.tool_calls.some(t => t.round === c.rounds.length - 1)) incomplete.push('the tool results were never sent');
    if (c.tool_calls.some(t => !t.answered && t.round < c.rounds.length - 1)) incomplete.push('a tool_use has no tool_result');
    if (session.status !== 'sealed') incomplete.push(`the session file is ${session.status}`);
    if (c._rejected.length) { c.status = 'rejected'; c.reasons = [...c._rejected, ...c._ineligible, ...incomplete]; }
    else if (c._ineligible.length) { c.status = 'ineligible'; c.reasons = [...c._ineligible, ...incomplete]; }
    else if (incomplete.length) { c.status = 'incomplete'; c.reasons = incomplete; }
    else { c.status = 'eligible'; c.reasons = []; }
  }

  const api = { canon, readSession, derive, fromHex };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.FlowSession = api;
})(this);
