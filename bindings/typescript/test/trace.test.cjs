"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Runtime, openTrace, diffTraces } = require("../dist/index.js");

const FIX = path.join(__dirname, "fixtures");
const ir = (n) => path.join(FIX, `${n}.ir.json`);
const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), "tstr_"));
const execDir = (root) => {
  const d = path.join(root, "score");
  return path.join(d, fs.readdirSync(d).find((x) => x.startsWith("exec_")));
};

function runScore(root, score = 10) {
  const rt = new Runtime(ir("score"), {
    traceDir: root,
    tools: { risk_check: () => ({ score, flagged: false }) },
  });
  rt.run(750);
  rt.close();
  return execDir(root);
}

test("trace manifest fields", () => {
  const t = openTrace(runScore(tmp()));
  assert.equal(t.flow, "score");
  assert.equal(t.status, "complete");
  assert.equal(t.input, 750);
  assert.equal(t.output, 10);
  assert.ok(t.irHash.startsWith("sha256:"));
  assert.ok(t.outputHash.startsWith("sha256:"));
});

test("nodes and the model_call carry resolved values", () => {
  const t = openTrace(runScore(tmp()));
  const kinds = new Set(t.nodes.map((n) => n.nodeKind));
  assert.ok(kinds.has("input") && kinds.has("output") && kinds.has("model_call"));
  const mc = t.modelCalls[0];
  assert.equal(mc.model, "risk-v1");
  assert.equal(mc.effectLevel, "model");
  assert.deepEqual(mc.output, { score: 10, flagged: false });
  assert.deepEqual(mc.invocations[0].inputs, { amount: 750 });
});

test("node lookup by id", () => {
  const t = openTrace(runScore(tmp()));
  assert.equal(t.node("n0").nodeKind, "input");
  assert.equal(t.node("does-not-exist"), undefined);
});

test("missing manifest throws", () => {
  assert.throws(() => openTrace(tmp()), /manifest/);
});

test("an argument shaped like a value reference reads back unchanged", () => {
  // The writer stores tool arguments as plain JSON, never wrapped, so an
  // argument {"hash": ...} is data, not a content address.
  const root = tmp();
  const rt = new Runtime(ir("lookup"), { traceDir: root, tools: { lookup: () => 7 } });
  assert.equal(rt.run({ hash: "sha256:not-a-stored-value" }), 7);
  rt.close();
  const d = path.join(root, "lookup_ref");
  const t = openTrace(path.join(d, fs.readdirSync(d).find((x) => x.startsWith("exec_"))));
  const call = t.nodes.find((n) => n.nodeKind === "tool_call");
  assert.deepEqual(call.invocations[0].inputs, { ref: { hash: "sha256:not-a-stored-value" } });
  assert.deepEqual(t.input, { hash: "sha256:not-a-stored-value" });
});

const snapshot = (dir) => {
  const out = {};
  const walk = (d) => {
    for (const name of fs.readdirSync(d).sort()) {
      const p = path.join(d, name);
      if (fs.statSync(p).isDirectory()) walk(p);
      else out[path.relative(dir, p)] = fs.readFileSync(p).toString("base64");
    }
  };
  walk(dir);
  return out;
};

test("opening, replaying and diffing a trace changes nothing in it", () => {
  delete process.env.FLOWD_AUDIT_LOG;
  const run = runScore(tmp());
  const before = snapshot(run);
  openTrace(run);
  const root = tmp();
  const ro = Runtime.open(ir("score"), { traceDir: root });
  ro.replay(run, root, {});
  ro.close();
  diffTraces(run, execDir(root));
  assert.deepEqual(snapshot(run), before);
});
