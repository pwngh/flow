/**
 * Cost estimates from exact usage and a price table, on `@pwngh/money`.
 *
 * The same rules as the Python binding's `flowd.money.cost`, checked against
 * the same cases (`conformance/money/cost.cases.json`): tokens times price
 * summed over every category of every call, divided once and rounded once
 * with `halfEven`. A call with no token count, or a nonzero category with no
 * price, makes the cost "unknown", never zero. A known cost is "estimated" and
 * names the table's version and SHA-256. Flow ships no price table.
 *
 * Prices and token counts arrive as JSON numbers, so they must be safe
 * integers (at most 2^53 - 1); larger values are refused rather than rounded.
 */

import * as crypto from "node:crypto";
import * as fs from "node:fs";
import type * as Money from "@pwngh/money" with { "resolution-mode": "import" };

// @pwngh/money is an ES module; Node loads it through require().
// eslint-disable-next-line @typescript-eslint/no-require-imports
const money: typeof Money = require("@pwngh/money");

export interface PriceTable {
  readonly version: string;
  readonly currency: string;
  readonly perTokens: bigint;
  readonly models: Readonly<Record<string, Readonly<Record<string, bigint>>>>;
  readonly sha256: string;
}

export interface Cost {
  readonly status: "estimated" | "unknown";
  readonly currency: string;
  readonly minor: bigint | null;
  /** The amount as `CUR:minor`, or null when the cost is unknown. */
  readonly wire: string | null;
  readonly reason: string | null;
  readonly tableVersion: string;
  readonly tableSha256: string;
}

export type Usage = Readonly<Record<string, unknown>> | null | undefined;

function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** Read a price table from JSON bytes; throws on any malformed field. */
export function priceTableFromBytes(data: Uint8Array | string): PriceTable {
  const bytes = typeof data === "string" ? Buffer.from(data, "utf8") : Buffer.from(data);
  const raw: unknown = JSON.parse(bytes.toString("utf8"));
  if (!isObject(raw)) throw new TypeError("price table: not a JSON object");
  const { version, currency, per_tokens: perTokens, models } = raw;
  if (typeof version !== "string" || version === "")
    throw new TypeError("price table: version must be a non-empty string");
  if (typeof currency !== "string" || money.decode(`${currency}:0`) === null)
    throw new TypeError("price table: currency must be a code such as USD");
  if (!Number.isSafeInteger(perTokens) || (perTokens as number) <= 0)
    throw new TypeError("price table: per_tokens must be a positive integer");
  if (!isObject(models)) throw new TypeError("price table: models must be an object");
  // Null-prototype objects keep any key, "__proto__" included, as Python does.
  const frozen: Record<string, Readonly<Record<string, bigint>>> = Object.create(null);
  for (const [model, prices] of Object.entries(models)) {
    if (!isObject(prices))
      throw new TypeError(`price table: prices for ${model} must be non-negative integers`);
    const row: Record<string, bigint> = Object.create(null);
    for (const [category, price] of Object.entries(prices)) {
      if (!Number.isSafeInteger(price) || (price as number) < 0)
        throw new TypeError(`price table: prices for ${model} must be non-negative integers`);
      row[category] = BigInt(price as number);
    }
    frozen[model] = Object.freeze(row);
  }
  return Object.freeze({
    version,
    currency,
    perTokens: BigInt(perTokens as number),
    models: Object.freeze(frozen),
    sha256: crypto.createHash("sha256").update(bytes).digest("hex"),
  });
}

export function loadPriceTable(path: string): PriceTable {
  return priceTableFromBytes(fs.readFileSync(path));
}

/** The cost of `[model, usage]` calls: summed exactly, divided and rounded once. */
export function estimateCost(
  calls: Iterable<readonly [string, Usage]>,
  table: PriceTable,
): Cost {
  const unknown = (reason: string): Cost => ({
    status: "unknown", currency: table.currency, minor: null, wire: null, reason,
    tableVersion: table.version, tableSha256: table.sha256,
  });
  let total = 0n;
  for (const [model, usage] of calls) {
    // Token counts are the top-level integers; breakdowns and labels are not.
    const counts = isObject(usage)
      ? Object.entries(usage).filter(([, t]) => Number.isInteger(t))
      : [];
    if (counts.length === 0) return unknown(`no usage reported for a ${model} call`);
    const prices = Object.hasOwn(table.models, model) ? table.models[model] : {};
    for (const [category, tokens] of counts as [string, number][]) {
      if (tokens < 0) return unknown(`negative ${category} for a ${model} call`);
      if (!Number.isSafeInteger(tokens)) return unknown(`${category} too large to read exactly`);
      if (tokens === 0) continue;
      if (!Object.hasOwn(prices, category)) return unknown(`no price for ${category} on ${model}`);
      total += BigInt(tokens) * prices[category];
    }
  }
  const minor = money.divRound(total, table.perTokens, "halfEven");
  return {
    status: "estimated", currency: table.currency, minor,
    wire: money.encode({ currency: table.currency, minor }), reason: null,
    tableVersion: table.version, tableSha256: table.sha256,
  };
}
