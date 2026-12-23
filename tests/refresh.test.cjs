const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const src = fs.readFileSync("src/poe2_quant/static/app.js", "utf8");
const snap = (version, hour = 7200) => ({generated_at: version, range:{max_hour_ts:hour}});
function setup(...responses) {
  const calls = [];
  const nodes = {};
  const ctx = { AbortSignal, window:{}, Date:class extends Date {static now(){return 11000000;}},
    document:{getElementById:id => nodes[id] ??= {}},
    fetch:async url => {
      calls.push(url);
      const result = responses.shift();
      if(result instanceof Error) throw result;
      return {ok:result !== null, status:503, json:async()=>result};
    }
  };
  vm.runInNewContext(src.replace("  init();", "  Object.assign(globalThis,{state,ensureStaticSnapshot,renderSync,autoRefresh});"), ctx);
  const ledger = {orders:[1,2]};
  Object.assign(ctx.state,{snapshot:snap(10), localStore:ledger, pairHistory:{old:true}, mode:"static"});
  return {ctx, calls, ledger, nodes, run:()=>ctx.ensureStaticSnapshot(true)};
}
test("unchanged release skips full download",async()=>{
  const {run,calls}=setup(10);
  assert.equal((await run()).generated_at,10);
  assert.equal(calls.length,1);
});
test("new snapshot clears history cache but keeps open orders",async()=>{
  const {run,ctx,ledger}=setup(11,snap(11));
  await run();
  assert.equal(ctx.state.pairHistory,null);
  assert.equal(ctx.state.localStore,ledger);
  assert.deepEqual(ledger.orders,[1,2]);
});
test("version endpoint unavailable falls back to full snapshot",async()=>{
  const {run}=setup(null,snap(12));
  assert.equal((await run()).generated_at,12);
});
for (const [label, value] of Object.entries({
  offline:new Error("timeout"), http:null, rollback:snap(9), oldHour:snap(11,3600),
  future:snap(11,14400), malformed:{}, inconsistent:snap(10)
})) test(label+" retains last good release",async()=>{
  const {run,ctx}=setup(11,value);
  await assert.rejects(run);
  assert.equal(ctx.state.snapshot.generated_at,10);
  assert.equal(ctx.state.pairHistory.old,true);
});
test("hidden and busy tabs do not start requests",()=>{
  const {ctx,calls}=setup();
  ctx.document.hidden=true;ctx.autoRefresh();
  ctx.document.hidden=false;ctx.state.busy=true;ctx.autoRefresh();
  assert.equal(calls.length,0);
});
test("tooltip distinguishes backend from browser check",()=>{
  const {ctx,nodes}=setup();
  ctx.state.snapshot.publication={generated_at:9900,trigger:"schedule"};
  ctx.state.lastCheck="03:04:05";
  ctx.renderSync(ctx.state.snapshot);
  assert.match(nodes["sync-text"].title,/定时自动更新/);
  assert.match(nodes["sync-text"].title,/03:04:05/);
});
for (const [source,label] of Object.entries({
  schedule:"🟢 定时自动更新", backup:"🟢 备用自动更新",
  push:"🔵 代码发布更新", manual:"🟡 人工手动更新"
})) {
  test("publication source: "+source,()=>{
    const {ctx,nodes}=setup();
    ctx.state.snapshot.publication={generated_at:9900,trigger:"workflow_dispatch",source};
    ctx.renderSync(ctx.state.snapshot);
    assert.ok(nodes["sync-text"].title.includes(label));
  });
}

test("all currency icons use client artwork, with at most one official fallback",()=>{
  const ctx={window:{},setTimeout:fn=>fn()};
  vm.runInNewContext(fs.readFileSync("src/poe2_quant/static/currencies.js","utf8"),ctx);
  vm.runInNewContext(src.replace("  init();","  Object.assign(globalThis,{currencyIcon,retryCurrencyIcon});"),ctx);
  for (const [id, item] of Object.entries(ctx.window.POE2Currencies.items)) {
    const html=ctx.currencyIcon(id);
    assert.ok(html.includes('src="https://cdn.poe2db.tw/image/'+item.art+'"'),id);
    const fallback=html.match(/data-fallback="([^"]+)"/)?.[1];
    assert.equal(fallback,item.icon ? "https://web.poecdn.com"+item.icon : undefined);
    const target={isConnected:true,src:"primary",dataset:{fallback},classList:{contains:()=>true},remove(){this.removed=true;}};
    ctx.retryCurrencyIcon({target});
    assert.equal(target.src,"primary");
    assert.equal(target.dataset.retried,"1");
    ctx.retryCurrencyIcon({target});
    if (fallback) {
      assert.equal(target.src,fallback);
      assert.ok(!target.removed);
      ctx.retryCurrencyIcon({target});
    }
    assert.ok(target.removed);
  }
});

test("ten active trades limit registration only; expensive bulk lots stay visible",()=>{
  const engine=require("../src/poe2_quant/static/engine.js");
  const market={league:"test",core_ids:{divine:"d",exalted:"e",chaos:"c"},
    rates_e:{divine:300,chaos:15,exalted:1},items:{},bands_12:{}};
  for(let i=0;i<24;i++) {
    market.items["item"+i]={name_sc:"item"+i,fee_known:true,gold_fee:1000};
    market.bands_12["item"+i+"|exalted"]={buy_hi:.5,buy_lo:.45,sell_lo:.65,sell_hi:.7,
      hourly_rate_x:1e6,active_ratio:1,bid_support_ratio:1,p_ref:.55,trend_pct:0};
  }
  const mem=new Map();
  const store=engine.createStore({getItem:k=>mem.get(k),setItem:(k,v)=>mem.set(k,v)});
  let state=store.startRound(market,{d:0,c:0,e:1000000},100);
  assert.equal(state.recommendations.length,24);
  for(let i=0;i<10;i++){
    const r=state.recommendations[0];
    assert.ok(r.pay_qty<=state.active_round.avail_e*.4);
    if(!i) assert.ok(r.gold_max>120000 && r.entry_cost_e>6000);
    state=store.placeOrder(market,r,101+i);
  }
  assert.equal(state.active_orders.length,10);
  assert.equal(state.recommendations.length,14);
  assert.throws(()=>store.placeOrder(market,state.recommendations[0],120),/10 笔/);
});
