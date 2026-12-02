/* web/lib/recorded.js — recorded model answers for the playground's examples.
 *
 * examples/recorded/<example>.json holds one answer per model() call of one run
 * of that example (format below). gen_examples.js copies each file into the
 * example's `recorded` field in examples.js. Without a key, the page answers a
 * model() call from a recording when the tool, its model id, its output type
 * and its arguments all match one recorded call; otherwise the tool gets its
 * type default, as before. The page labels every recorded answer, and marks a
 * synthetic one (written by hand, not by a model) as synthetic.
 *
 *   { "format": "flow-playground-recording", "version": 1,
 *     "source": "model" | "synthetic",
 *     "model": "<model id>" (model only), "recorded_at": "YYYY-MM-DD" (model only),
 *     "note": "<optional>",
 *     "calls": [ { "tool", "model_id", "output_type", "args": {..}, "output": <json>,
 *                  "usage": {..} (optional: the API's integer token counts) } ] }
 */
(function (root) {
  /* JSON with sorted keys, so argument order never decides a match. */
  function canon(v) {
    if (Array.isArray(v)) return '[' + v.map(canon).join(',') + ']';
    if (v && typeof v === 'object')
      return '{' + Object.keys(v).sort().map(k => JSON.stringify(k) + ':' + canon(v[k])).join(',') + '}';
    return JSON.stringify(v);
  }
  const keyOf = (tool, modelId, outputType, args) =>
    [tool, modelId || '', outputType || '', canon(args)].join('|');

  /* Throws on a malformed recording, so a bad file fails the build. */
  function validate(rec, where) {
    const bad = msg => { throw new Error(where + ': ' + msg); };
    if (!rec || rec.format !== 'flow-playground-recording' || rec.version !== 1)
      bad('format must be flow-playground-recording, version 1');
    if (rec.source !== 'model' && rec.source !== 'synthetic') bad('source must be "model" or "synthetic"');
    if (rec.source === 'model' && (!rec.model || !/^\d{4}-\d{2}-\d{2}$/.test(rec.recorded_at || '')))
      bad('a model recording needs model and recorded_at (YYYY-MM-DD)');
    if (!Array.isArray(rec.calls) || !rec.calls.length) bad('calls must be a non-empty list');
    for (const c of rec.calls)
      if (!c || typeof c.tool !== 'string' || typeof c.model_id !== 'string' || typeof c.output_type !== 'string' ||
          !c.args || typeof c.args !== 'object' || !('output' in c))
        bad('each call needs tool, model_id, output_type, args and output');
    return rec;
  }

  /* examples: the EXAMPLES map. Returns key -> { output (JSON text), label }.
   * Two recordings of the same call with different answers throw. */
  function recordedIndex(examples) {
    const index = {};
    for (const name of Object.keys(examples || {})) {
      const rec = examples[name].recorded;
      if (!rec) continue;
      const label = rec.source === 'synthetic'
        ? 'synthetic sample answer, written by hand, not by a model'
        : 'recorded answer from ' + rec.model + ', ' + rec.recorded_at;
      for (const c of rec.calls) {
        const key = keyOf(c.tool, c.model_id, c.output_type, c.args);
        const entry = { key, output: JSON.stringify(c.output), label, synthetic: rec.source === 'synthetic',
                        cost: c.usage ? { model: rec.model, usage: c.usage } : null };
        const had = index[key];
        if (had && (had.output !== entry.output || had.label !== label))
          throw new Error(`examples/recorded/${name}.json: ${c.tool} is recorded twice with different answers`);
        index[key] = entry;
      }
    }
    return index;
  }

  /* The recorded answer for one call, or null. argsJson is what the runtime passed. */
  function recordedAnswer(index, tool, modelId, outputType, argsJson) {
    let args;
    try { args = JSON.parse(argsJson || '{}'); } catch (_) { return null; }
    return index[keyOf(tool, modelId, outputType, args)] || null;
  }

  const api = { canon, keyOf, validate, recordedIndex, recordedAnswer };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.FlowRecorded = api;
})(this);
