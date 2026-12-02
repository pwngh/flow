"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const money = require("@pwngh/money");
const { estimateCost, priceTableFromBytes } = require("../dist/index.js");

const CASES = JSON.parse(fs.readFileSync(
  path.join(__dirname, "..", "..", "..", "conformance", "money", "cost.cases.json"), "utf8"));
const table = (overrides = {}) =>
  priceTableFromBytes(JSON.stringify({ ...CASES.table, ...overrides }));

test("@pwngh/money is exactly 0.3.0 and its self test is empty", () => {
  const pkg = require("@pwngh/money/package.json");
  assert.equal(pkg.version, "0.3.0");
  assert.equal(require("../package.json").dependencies["@pwngh/money"], "0.3.0");
  assert.deepEqual(money.selfTest(), []);
});

test("summed then rounded once", () => {
  const cost = estimateCost(Array(2).fill(["model-cent", { input_tokens: 600000 }]), table());
  assert.equal(cost.status, "estimated");
  assert.equal(cost.minor, 1n);
  assert.equal(cost.wire, "USD:1");
});

for (const c of CASES.cases) {
  test(`shared case: ${c.name}`, () => {
    const cost = estimateCost(c.calls, table());
    assert.equal(cost.status, c.want.status);
    if (cost.status === "estimated") {
      assert.equal(cost.wire, c.want.wire);
      assert.equal(cost.reason, null);
    } else {
      assert.equal(cost.minor, null);
      assert.equal(cost.wire, null);
      assert.ok(cost.reason);
    }
  });
}

test("the reason an unknown cost gives", () => {
  const cost = estimateCost([["model-cent", { input_tokens: 10, output_tokens: 5 }]], table());
  assert.equal(cost.reason, "no price for output_tokens on model-cent");
});

test("a cost names the table's version and hash", () => {
  const bytes = JSON.stringify(CASES.table);
  const cost = estimateCost([], priceTableFromBytes(bytes));
  assert.equal(cost.tableVersion, "synthetic-1");
  assert.equal(cost.tableSha256, crypto.createHash("sha256").update(bytes).digest("hex"));
});

test("a table cannot change under its hash", () => {
  const t = table();
  assert.ok(Object.isFrozen(t) && Object.isFrozen(t.models) && Object.isFrozen(t.models["model-a"]));
});

test("a total outside 64 bits throws", () => {
  const t = table({ per_tokens: 1, models: { m: { input_tokens: 2048 } } });
  assert.throws(() => estimateCost([["m", { input_tokens: 2 ** 53 - 1 }]], t), RangeError);
});

for (const bad of [
  { per_tokens: 0 }, { per_tokens: 1.5 }, { currency: "usd" }, { version: 3 },
  { models: { m: { input_tokens: 0.3 } } }, { models: { m: { input_tokens: -1 } } },
  { models: { m: { input_tokens: true } } }, { per_tokens: 2 ** 53 },
]) {
  test(`bad table refused: ${JSON.stringify(bad)}`, () => {
    assert.throws(() => table(bad), { name: "TypeError", message: /^price table: / });
  });
}
