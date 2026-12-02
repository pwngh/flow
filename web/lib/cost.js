/* web/lib/cost.js — estimated cost of a run's model calls, from integer usage.
 *
 * Usage is the token counts the API reports, kept as integers. Cost is derived
 * once, at display time, with @pwngh/money (web/vendor/money.js): every
 * category's tokens times its price, summed over every call, then divided once
 * and rounded once with halfEven. A call without usage, a model without a row,
 * or a nonzero category without a price makes the cost unknown, never zero.
 *
 * Prices are integers in the currency's minor unit (cents) per `per_tokens`
 * tokens. The page ships SAMPLE_PRICES only: made-up numbers to show the
 * arithmetic, not Anthropic's prices.
 */
(function (root) {
  const SAMPLE_PRICES = {
    version: 'sample-1',
    note: 'sample prices, not Anthropic prices',
    currency: 'USD',
    per_tokens: 1000000,
    models: {
      'claude-haiku-4-5':  { input_tokens: 100, output_tokens: 500,  cache_creation_input_tokens: 125, cache_read_input_tokens: 10 },
      'claude-sonnet-4-6': { input_tokens: 300, output_tokens: 1500, cache_creation_input_tokens: 375, cache_read_input_tokens: 30 },
      'claude-opus-4-8':   { input_tokens: 500, output_tokens: 2500, cache_creation_input_tokens: 625, cache_read_input_tokens: 50 },
    },
  };

  /* calls: [{ model, usage }]. money: the @pwngh/money module.
   * Returns { known: true, minor (bigint), text } or { known: false, reason }. */
  function estimateCost(calls, table, money) {
    const unknown = reason => ({ known: false, reason });
    if (!calls.length) return unknown('no model calls');
    let sum = 0n;
    for (const c of calls) {
      if (!c || !c.usage || typeof c.usage !== 'object' ||
          !Object.values(c.usage).some(Number.isInteger)) return unknown('a call has no usage');
      for (const [cat, n] of Object.entries(c.usage)) {
        if (!Number.isInteger(n) || n === 0) continue;   /* integer counts only; a zero needs no price */
        const row = table.models[c.model];
        if (!row) return unknown(`no price for ${c.model}`);
        if (!Number.isInteger(row[cat])) return unknown(`no price for ${cat}`);
        sum += BigInt(n) * BigInt(row[cat]);
      }
    }
    const minor = money.divRound(sum, BigInt(table.per_tokens), 'halfEven');
    return { known: true, minor, text: money.format(minor, money.exponent(table.currency)) + ' ' + table.currency };
  }

  /* The reported integer counts, summed per category over every call. */
  function usageTotals(calls) {
    const tokens = {};
    for (const c of calls)
      for (const [cat, n] of Object.entries((c && c.usage) || {}))
        if (Number.isInteger(n)) tokens[cat] = (tokens[cat] || 0) + n;
    return tokens;
  }

  const api = { SAMPLE_PRICES, estimateCost, usageTotals };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.FlowCost = api;
})(this);
