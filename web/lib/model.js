/* web/lib/model.js — the request the playground sends for one model() tool call.
 *
 * Shared by index.html (live mode) and scripts/record_examples.mjs, so a
 * recorded answer comes from the same request a visitor's key would send.
 * typeToSchema turns a Flow type into JSON Schema (null when it cannot);
 * modelRequestBody builds the Messages API body for one call.
 */
(function (root) {
  function typeToSchema(name, types, depth) {
    depth = depth || 0;
    if (depth > 6) return null;
    const prim = { int: 'integer', float: 'number', string: 'string', bool: 'boolean' }[name];
    if (prim) return { type: prim };
    if (name && name[0] === '[' && name.endsWith(']')) {
      const e = typeToSchema(name.slice(1, -1).trim(), types, depth + 1);
      return e ? { type: 'array', items: e } : null;
    }
    const t = (types || []).find(x => x.name === name);
    if (t && t.kind === 'record') {
      const properties = {}, required = [];
      for (const f of t.fields) {
        const s = typeToSchema(f.type, types, depth + 1);
        if (!s) return null;
        properties[f.name] = s; required.push(f.name);
      }
      return { type: 'object', properties, required, additionalProperties: false };
    }
    return null;
  }

  /* call: { name, args (the JSON string the runtime passed), output (type name) } */
  function modelRequestBody(call, types, model) {
    const schema = typeToSchema(call.output, types, 0);
    const body = {
      model,
      max_tokens: 1024,
      system: 'You implement the tool `' + call.name + '` in a typed data pipeline. Infer its ' +
              'behaviour from its name, decide the result for the given arguments, and return ' +
              'only a JSON value of its declared output type' +
              (schema ? '.' : ' (type: ' + call.output + ').'),
      messages: [{ role: 'user', content: 'Arguments: ' + (call.args || '{}') }],
    };
    if (schema) body.output_config = { format: { type: 'json_schema', schema } };
    return body;
  }

  const api = { typeToSchema, modelRequestBody };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.FlowModel = api;
})(this);
