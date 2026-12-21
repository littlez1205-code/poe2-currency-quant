const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync("src/poe2_quant/static/app.js", "utf8");
const context = { window: {}, Date: { now: () => 100000000 } };
vm.runInNewContext(source.replace("  init();", "  Object.assign(globalThis, { freshness, blocked, unitPrice, rateLine, ensureStaticSnapshot, state });"), context);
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
assert.equal(context.rateLine(rates), "1 D ≈ 25 C ≈ 300 E");
assert.equal(context.rateLine({ divine: 301.8, chaos: 12.45 }), "1 D ≈ 24.24 C ≈ 301.8 E");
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

const { diagnoseOrders } = require("../src/poe2_quant/static/engine.js");
const band = { p_last: 50, last_trade_hour: 3600 };
const market = {core_ids:{exalted:"E"}, bands_12:{"item|exalted":band}};
for (const leg of [1,2]) {
  const order = {leg, status:"placed", updated_at:7300, est_wait_minutes:100,
    pay_currency_id:leg === 1 ? "E":"item", recv_currency_id:leg === 1 ? "item":"E",
    ref_price_hi:30, ref_price_lo:80};
  const advice = time => diagnoseOrders(market,[order],time)[0].advice_code;
  band.last_trade_hour = 3600;
  assert.equal(advice(7300), "wait");
  assert.equal(advice(10800), "wait");
  band.last_trade_hour = 7200;
  assert.equal(advice(10800), "cancel_drifted");
  assert.equal(advice(20000), "cancel_drifted");
  band.last_trade_hour = 3600;
  assert.equal(advice(20000), "cancel_stale");
}
