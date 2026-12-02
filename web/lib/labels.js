/* web/lib/labels.js — display labels for tool calls: read, change or unknown, with their source.
 *
 * A port of Python's flowd/session/labels.py. The rules are not copied: the
 * build (gen_examples.js) reads bindings/python/flowd/session/label_rules.json,
 * the file Python uses, into web/sessions.js, and verify.js runs the shared
 * cases in conformance/labels/ against this file. Labels are for reading a
 * session; they never grant permission and never decide the release gate.
 *
 *   labelTool(tool, rules, user?) -> Promise<{ label, source, why }>
 *
 * Order: a label a person accepted (source "user", for the exact definition),
 * then Claude Code's own tools, the words in the tool's name, the words in the
 * first sentence of its description (source "name"), else unknown ("none").
 */
(function (root) {
  const MCP_PREFIX = /^mcp__.+?__/;
  /* A sentence ends at . ? or ! before a space, or at a blank line. "Space" is
   * Python's \s, which differs from JavaScript's (\x1c-\x1f and \x85 in, \ufeff out). */
  const WS = '[\\t\\n\\v\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]';
  const SENTENCE_END = new RegExp('[.?!](' + WS + '|$)|\\n' + WS + '*\\n');

  function words(text) {
    const spaced = text.replace(/([a-z0-9])([A-Z])/g, '$1 $2')    /* camelCase */
                       .replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2'); /* SQLQuery */
    return spaced.toLowerCase().match(/[a-z]+/g) || [];
  }

  function forms(word) {
    const f = new Set([word, word + 's', word + 'es', word + 'ed', word + 'ing']);
    if (word.endsWith('e')) { f.add(word + 'd'); f.add(word.slice(0, -1) + 'ing'); }
    if (word.endsWith('y')) { f.add(word.slice(0, -1) + 'ies'); f.add(word.slice(0, -1) + 'ied'); }
    if (/^.*[^aeiou][aeiou][bdglmnprt]$/.test(word)) {                /* stop -> stopped */
      f.add(word + word.slice(-1) + 'ed'); f.add(word + word.slice(-1) + 'ing');
    }
    return f;
  }

  const indexes = new WeakMap();
  function index(rules, kind) {
    let byKind = indexes.get(rules);
    if (!byKind) indexes.set(rules, byKind = {});
    if (byKind[kind]) return byKind[kind];
    const idx = new Map();
    for (const label of ['read', 'change'])
      for (const word of rules[kind][label])
        for (const form of forms(word))
          if (idx.get(form) !== 'change') idx.set(form, label);   /* change wins a clash */
    return byKind[kind] = idx;
  }

  function match(ws, rules, kind) {
    const idx = index(rules, kind), found = new Map();
    for (const w of ws) if (idx.has(w) && !found.has(w)) found.set(w, idx.get(w));
    for (const label of ['change', 'read'])
      for (const [w, lab] of found) if (lab === label) return [label, w];
    return null;
  }

  function firstSentence(description) {
    const m = SENTENCE_END.exec(description);
    return m ? description.slice(0, m.index) : description;
  }

  /* SHA-256 of the definition as canonical JSON, without cache_control. */
  async function definitionSha256(tool, canon) {
    const def = Object.fromEntries(Object.entries(tool).filter(([k]) => k !== 'cache_control'));
    const digest = await globalThis.crypto.subtle.digest('SHA-256', new TextEncoder().encode(canon(def)));
    return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('');
  }

  /* user: [{ tool, sha256, label }] a person accepted; canon: RFC 8785 (session.js). */
  async function labelTool(tool, rules, user, canon) {
    const name = typeof tool.name === 'string' ? tool.name : (tool.name ? String(tool.name) : '');
    if (user && user.length) {
      const sha = await definitionSha256(tool, canon);
      const chosen = user.find(e => e.tool === name && e.sha256 === sha);
      if (chosen && (chosen.label === 'read' || chosen.label === 'change'))
        return { label: chosen.label, source: 'user', why: null };
    }
    if (Object.prototype.hasOwnProperty.call(rules.claude_code, name))
      return { label: rules.claude_code[name], source: 'name', why: 'claude_code' };
    let hit = match(words(name.replace(MCP_PREFIX, '')), rules, 'name');
    if (hit) return { label: hit[0], source: 'name', why: 'name: ' + hit[1] };
    if (typeof tool.description === 'string') {
      hit = match(words(firstSentence(tool.description)), rules, 'description');
      if (hit) return { label: hit[0], source: 'name', why: 'description: ' + hit[1] };
    }
    return { label: 'unknown', source: 'none', why: null };
  }

  const api = { labelTool, firstSentence };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.FlowLabels = api;
})(this);
