const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync("src/poe2_quant/static/app.js", "utf8");
const context = { window: {}, Date: { now: () => 100000000 } };
vm.runInNewContext(source.replace("  init();", "  Object.assign(globalThis, { freshness, blocked, unitPrice, convertRates, ensureStaticSnapshot, state });"), context);
for (const [age, level, block] of [
  [7199, "fresh", false], [7200, "delayed", false],
  [10799, "delayed", false], [10800, "expired", true],
  [-301, "invalid", true], [NaN, "invalid", true],
]) {
  const data = { range: { max_hour_ts: 100000 - age } };
  assert.equal(context.freshness(data), level);
  assert.equal(context.blocked(data), block);
}

const rates = { divine: 300, chaos: 12 };
assert.equal(context.convertRates(rates, "D", 1), "≈ 25 C ≈ 300 E");
assert.equal(context.convertRates(rates, "C", 25), "≈ 1 D ≈ 300 E");
assert.equal(context.convertRates(rates, "E", 600), "≈ 2 D ≈ 50 C");
assert.match(context.unitPrice(60, 3, 4, "E"), /15 ~ 20 E/);
assert.match(context.unitPrice(3, 60, 90, "C", true), /20 ~ 30 C/);
context.AbortSignal = AbortSignal;
context.state.snapshot = { generated_at: 1 };
const responses = [1, 2, { generated_at: 2, range: { max_hour_ts: 90000 } }];
context.fetch = async () => ({ ok: true, json: async () => responses.shift() });
(async () => {
  assert.equal((await context.ensureStaticSnapshot(true)).generated_at, 1);
  assert.equal((await context.ensureStaticSnapshot(true)).generated_at, 2);
  assert.equal(responses.length, 0);
})().catch(err => { console.error(err); process.exitCode = 1; });
