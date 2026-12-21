const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync("src/poe2_quant/static/app.js", "utf8");
const context = { window: {}, Date: { now: () => 100000000 } };
vm.runInNewContext(source.replace("  init();", "  Object.assign(globalThis, { freshness, blocked });"), context);
for (const [age, level, block] of [
  [7199, "fresh", false], [7200, "delayed", false],
  [10799, "delayed", false], [10800, "expired", true],
  [-301, "invalid", true], [NaN, "invalid", true],
]) {
  const data = { range: { max_hour_ts: 100000 - age } };
  assert.equal(context.freshness(data), level);
  assert.equal(context.blocked(data), block);
}
