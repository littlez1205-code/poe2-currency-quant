/* Browser-side passive round engine mirroring advisor.py & server.py for GitHub Pages. */
(function (root) {
  const STORAGE_KEY = "poe2_passive_rounds_v1";
  const MIN_PROFIT_E = 100;
  const CORE_KEYS = ["divine", "chaos", "exalted"];
  const CORE_LABELS = { divine: "D", chaos: "C", exalted: "E" };

  const SINGLE_ORDER_SOFT_CAP_E = 6000.0;
  const SINGLE_ORDER_GOLD_SOFT_CAP = 120000;
  const MAX_ACTIVE_ORDERS = 5;
  const MAX_PENDING_ACTIONS = 3;
  const ORDER_CANCEL_COOLDOWN_SECONDS = 2700;

  function clip(lo, hi, val) {
    return Math.max(lo, Math.min(hi, val));
  }

  function safeInt(val, def = 0) {
    const n = Number(val);
    if (!Number.isFinite(n)) return def;
    return Math.max(0, Math.floor(n));
  }

  function nowSec(override) {
    return override !== undefined && override !== null ? Math.floor(override) : Math.floor(Date.now() / 1000);
  }

  function fmtRate(val) {
    if (val >= 100) return val.toFixed(1);
    if (val >= 10) return val.toFixed(2);
    if (val >= 1) return val.toFixed(3);
    return val.toFixed(4);
  }

  function baseKeyFor(snap, cid) {
    const cids = snap.core_ids || {};
    if (cid === cids.divine) return "divine";
    if (cid === cids.chaos) return "chaos";
    if (cid === cids.exalted) return "exalted";
    return cid;
  }

  function shortSymbol(snap, cid) {
    const k = baseKeyFor(snap, cid);
    if (CORE_LABELS[k]) return CORE_LABELS[k];
    return snap.items?.[cid]?.name_sc || String(cid).split("/").pop();
  }

  function itemMeta(snap, cid) {
    return (
      snap.items?.[cid] || {
        name_sc: String(cid).split("/").pop(),
        name_en: String(cid).split("/").pop(),
        category_sc: "",
        gold_fee: 0,
        fee_known: false,
        price_e: 0,
      }
    );
  }

  function estimateUnitGoldFee(snap, cid, unitPriceE) {
    const meta = itemMeta(snap, cid);
    if (meta.fee_known && meta.gold_fee > 0) return [Math.floor(meta.gold_fee), true];
    if (unitPriceE >= 200) return [900, false];
    if (unitPriceE >= 40) return [500, false];
    if (unitPriceE >= 10) return [250, false];
    return [120, false];
  }

  function computeGoldMetrics(snap, recvId, recvMin, recvMax, turnoverE, unitPriceE = 1.0) {
    const [unitFee, exact] = estimateUnitGoldFee(snap, recvId, unitPriceE);
    const gMin = Math.max(0, Math.round(unitFee * Math.max(1, recvMin)));
    const gMax = Math.max(gMin, Math.round(unitFee * Math.max(1, recvMax)));
    const gMid = 0.5 * (gMin + gMax);
    const goldPer100e = gMid / Math.max(1.0, turnoverE / 100.0);
    const intensityScore = clip(0, 100, (100 * Math.log1p(goldPer100e / 250.0)) / Math.log1p(40.0));
    const qtyMid = 0.5 * (Math.max(1, recvMin) + Math.max(1, recvMax));
    const qtyScore = clip(0, 100, (100 * Math.log1p(qtyMid / 5.0)) / Math.log1p(100.0));
    const weight = Math.round((0.65 * intensityScore + 0.35 * qtyScore) * 10) / 10;
    const level = weight <= 36 ? "省金" : weight <= 64 ? "适中" : "费金";
    return { unit_fee: unitFee, fee_exact: exact, gold_min: gMin, gold_max: gMax, gold_weight: weight, gold_level: level };
  }

  function choosePayQty(avail, unitPriceInQ, hourlyRateX, baseE) {
    if (avail < 1 || unitPriceInQ <= 0) return 0;
    const walletCap = avail <= 3 ? avail : Math.max(1, Math.floor(avail * 0.4));
    const volCapQ = Math.max(1, Math.floor(hourlyRateX * 0.12 * unitPriceInQ));
    const eCapQ = Math.max(1, Math.floor(SINGLE_ORDER_SOFT_CAP_E / Math.max(1e-9, baseE)));
    let payQty = Math.min(walletCap, volCapQ, eCapQ);
    if (payQty < unitPriceInQ) {
      if (avail >= unitPriceInQ && unitPriceInQ <= volCapQ) {
        payQty = Math.ceil(unitPriceInQ);
      } else {
        return 0;
      }
    }
    return Math.max(0, Math.min(avail, payQty));
  }

  function rateByKey(snap, key) {
    const r = snap.rates_e || {};
    if (key === "divine") return Number(r.divine || 250);
    if (key === "chaos") return Number(r.chaos || 15);
    return 1.0;
  }

  function rateById(snap, cid) {
    return rateByKey(snap, baseKeyFor(snap, cid));
  }

  // Compare whole-lot proceeds. A converted price is never an executable market.
  function sellQuotes(snap, item, qty, cost, plan) {
    const refE = plan ? plan.sell_recv_min * snap.rates_e[baseKeyFor(snap, plan.target_sell_currency_id)] / qty :
      Number(snap.items?.[item]?.price_e || NaN);
    return CORE_KEYS.map(key => {
      const id = snap.core_ids[key], symbol = CORE_LABELS[key];
      const band = findBand(snap, item, id);
      const rate = Number(snap.rates_e[key]);
      const planned = plan?.target_sell_currency_id === id;
      const total = Math.floor(qty * band?.sell_lo);
      const valid = rate > 0 && total >= 1 && Number.isSafeInteger(total) && !!band;
      const thin = valid && (band.active_ratio < .65 || band.bid_support_ratio < .55 ||
        band.trend_pct < -10 || qty > Math.max(1, band.hourly_rate_x * .12));
      return { id, symbol, planned, valid, thin, total,
        price: valid ? total / qty : refE / rate,
        pnl: valid ? total * rate - cost : null };
    });
  }

  function parseBands(snap) {
    const out = [];
    const raw = snap.bands_12 || {};
    const cids = snap.core_ids || {};
    for (const [k, b] of Object.entries(raw)) {
      const idx = k.lastIndexOf("|");
      if (idx <= 0) continue;
      const itemId = k.slice(0, idx);
      const qKey = k.slice(idx + 1);
      if (!cids[qKey]) continue;
      out.push({ itemId, qKey, quoteId: cids[qKey], band: b });
    }
    return out;
  }

  function findBand(snap, itemId, quoteId) {
    const qKey = baseKeyFor(snap, quoteId);
    return snap.bands_12?.[`${itemId}|${qKey}`] || null;
  }

  function evaluateRecommendations(snap, availWallet, activeOrders, closedOrders, tsNow, maxItems = 5) {
    const openCount = activeOrders.filter((o) => o.status === "placed" || o.status === "holding").length;
    if (openCount >= MAX_ACTIVE_ORDERS) return [[], "slots_full"];

    const pendingActions = activeOrders.filter(
      (o) => o.status === "holding" || o.advice_code === "cancel_stale" || o.advice_code === "cancel_drifted"
    ).length;
    if (pendingActions >= MAX_PENDING_ACTIONS) return [[], "action_pending"];

    const limit = Math.max(1, Math.min(maxItems, MAX_ACTIVE_ORDERS - openCount));
    const totalUnits = CORE_KEYS.reduce((s, k) => s + Math.max(0, Math.floor(availWallet[k] || 0)), 0);
    if (totalUnits <= 0) return [[], "no_opportunity"];

    const cids = snap.core_ids || {};
    const coreIdSet = new Set([cids.exalted, cids.chaos, cids.divine]);
    const busyItems = new Set();
    const activeByKey = { divine: 0, chaos: 0, exalted: 0 };

    for (const o of activeOrders) {
      if (o.status === "placed" || o.status === "holding") {
        if (!coreIdSet.has(o.recv_currency_id)) busyItems.add(o.recv_currency_id);
        if (!coreIdSet.has(o.pay_currency_id)) busyItems.add(o.pay_currency_id);
        if (Number(o.leg) === 1) {
          const pk = baseKeyFor(snap, o.pay_currency_id);
          if (pk in activeByKey) activeByKey[pk] += 1;
        }
      }
    }

    for (const o of closedOrders || []) {
      if (o.status !== "cancelled") continue;
      const cts = Number(o.closed_at || o.updated_at || 0);
      if (cts > 0 && tsNow - cts <= ORDER_CANCEL_COOLDOWN_SECONDS) {
        if (!coreIdSet.has(o.recv_currency_id)) busyItems.add(o.recv_currency_id);
        if (!coreIdSet.has(o.pay_currency_id)) busyItems.add(o.pay_currency_id);
      }
    }

    const bands = parseBands(snap);
    const candidates = [];

    // Strategy 1: Interval Flip
    for (const baseKey of CORE_KEYS) {
      const avail = Math.max(0, Math.floor(availWallet[baseKey] || 0));
      if (avail < 1) continue;
      const baseId = cids[baseKey];
      const baseSym = CORE_LABELS[baseKey];
      const baseE = rateByKey(snap, baseKey);

      for (const { itemId, quoteId, band } of bands) {
        if (quoteId !== baseId || coreIdSet.has(itemId) || busyItems.has(itemId)) continue;
        if (band.active_ratio < 0.65 || band.bid_support_ratio < 0.55 || band.trend_pct < -10.0) continue;
        const itemPriceE = band.p_ref * baseE;
        if (itemPriceE < 1.0) continue;

        let payQty = choosePayQty(avail, band.buy_hi, band.hourly_rate_x, baseE);
        if (payQty < 1) continue;
        const recvMin = Math.floor(payQty / band.buy_hi);
        if (recvMin < 1) continue;
        let recvMax = Math.max(recvMin, Math.floor(payQty / band.buy_lo));
        const actualPayHi = Math.ceil(recvMin * band.buy_hi);
        if (actualPayHi < payQty && actualPayHi >= 1) {
          payQty = actualPayHi;
          recvMax = Math.max(recvMin, Math.floor(payQty / band.buy_lo));
        }

        const sellRecvMin = Math.floor(recvMin * band.sell_lo);
        const sellRecvMax = Math.floor(recvMax * band.sell_hi);
        const costE = payQty * baseE;
        const profitMin = (sellRecvMin - payQty) * baseE;
        const profitMax = (sellRecvMax - payQty) * baseE;
        const midProfit = 0.5 * (profitMin + profitMax);
        if (!(profitMin >= MIN_PROFIT_E)) continue;

        const g1 = computeGoldMetrics(snap, itemId, recvMin, recvMax, costE, itemPriceE);
        const g2 = computeGoldMetrics(snap, baseId, Math.max(1, sellRecvMin), Math.max(1, sellRecvMax), Math.max(1, sellRecvMax * baseE), baseE);
        const goldMin = g1.gold_min + g2.gold_min;
        const goldMax = g1.gold_max + g2.gold_max;
        if (goldMax > SINGLE_ORDER_GOLD_SOFT_CAP && recvMin > 1) continue;
        const goldWeight = Math.round((0.55 * g1.gold_weight + 0.45 * g2.gold_weight) * 10) / 10;
        const goldLevel = goldWeight <= 36 ? "省金" : goldWeight <= 64 ? "适中" : "费金";
        const estWaitMin = Math.round(clip(12, 240, 60 * (recvMax / Math.max(0.2, 0.12 * band.hourly_rate_x)) * 1.4));
        const fillProb = clip(0.35, 0.95, 0.45 * band.active_ratio + 0.35 * band.two_sided_ratio + 0.2 * (1 - Math.min(1, band.vwap_cv * 2.5)));
        const score =
          (45 * Math.log1p(Math.max(0, midProfit))) / Math.log1p(120) +
          25 * fillProb +
          20 * (1 - goldWeight / 100) +
          10 * Math.exp(-estWaitMin / 90);
        const meta = itemMeta(snap, itemId);
        candidates.push({
          id: `flip:${baseKey}:${itemId}`,
          strategy: "interval_flip",
          strategy_label: "区间波段",
          item_id: itemId,
          item_name_sc: meta.name_sc,
          item_name_en: meta.name_en,
          category_sc: meta.category_sc,
          pay_currency_id: baseId,
          pay_currency_key: baseKey,
          pay_symbol: baseSym,
          pay_qty: payQty,
          recv_currency_id: itemId,
          recv_name_sc: meta.name_sc,
          recv_qty_min: recvMin,
          recv_qty_max: recvMax,
          buy_price_lo: Number(band.buy_lo.toFixed(4)),
          buy_price_hi: Number(band.buy_hi.toFixed(4)),
          target_sell_currency_id: baseId,
          target_sell_symbol: baseSym,
          target_sell_price_lo: Number(band.sell_lo.toFixed(4)),
          target_sell_price_hi: Number(band.sell_hi.toFixed(4)),
          sell_recv_min: sellRecvMin,
          sell_recv_max: sellRecvMax,
          entry_cost_e: Number(costE.toFixed(1)),
          est_profit_e_min: Number(profitMin.toFixed(1)),
          est_profit_e_max: Number(profitMax.toFixed(1)),
          gold_min: goldMin,
          gold_max: goldMax,
          gold_weight: goldWeight,
          gold_level: goldLevel,
          est_wait_minutes: estWaitMin,
          score: Number(score.toFixed(2)),
        });
      }
    }

    // Strategy 2: Cross-currency route
    const byItem = new Map();
    for (const { itemId, qKey, band } of bands) {
      if (coreIdSet.has(itemId) || busyItems.has(itemId)) continue;
      if (band.active_ratio >= 0.65 && band.bid_support_ratio >= 0.55 && band.trend_pct >= -8.0) {
        if (!byItem.has(itemId)) byItem.set(itemId, {});
        byItem.get(itemId)[qKey] = band;
      }
    }
    for (const [itemId, qmap] of byItem.entries()) {
      const keys = Object.keys(qmap);
      if (keys.length < 2) continue;
      for (const inKey of keys) {
        const avail = Math.max(0, Math.floor(availWallet[inKey] || 0));
        if (avail < 1) continue;
        const inBand = qmap[inKey];
        const inId = cids[inKey];
        const inE = rateByKey(snap, inKey);
        const itemE = inBand.p_ref * inE;
        if (itemE < 1.0) continue;

        for (const outKey of keys) {
          if (outKey === inKey) continue;
          const outBand = qmap[outKey];
          const outId = cids[outKey];
          const outE = rateByKey(snap, outKey);
          const edgeMidPct = ((outBand.p_ref * outE - inBand.p_ref * inE) / Math.max(1e-9, inBand.p_ref * inE)) * 100;
          if (edgeMidPct < 4.5 || edgeMidPct > 35.0) continue;

          let buyLo = Math.min(inBand.p50, inBand.p_ref * 0.995);
          const buyHi = inBand.p_ref * 1.01;
          if (buyLo > buyHi) buyLo = buyHi * 0.98;
          const sellLo = outBand.sell_lo;
          let sellHi = Math.max(outBand.p50, outBand.p_ref * 1.015);
          if (sellHi < sellLo) sellHi = sellLo * 1.02;

          const effHourly = Math.min(inBand.hourly_rate_x, outBand.hourly_rate_x);
          let payQty = choosePayQty(avail, buyHi, effHourly, inE);
          if (payQty < 1) continue;
          const recvMin = Math.floor(payQty / buyHi);
          if (recvMin < 1) continue;
          let recvMax = Math.max(recvMin, Math.floor(payQty / buyLo));
          const actualPayHi = Math.ceil(recvMin * buyHi);
          if (actualPayHi < payQty && actualPayHi >= 1) {
            payQty = actualPayHi;
            recvMax = Math.max(recvMin, Math.floor(payQty / buyLo));
          }
          const sellRecvMin = Math.floor(recvMin * sellLo);
          const sellRecvMax = Math.floor(recvMax * sellHi);
          if (sellRecvMin < 1) continue;

          const costE = payQty * inE;
          const profitMin = sellRecvMin * outE - costE;
          const profitMax = sellRecvMax * outE - costE;
          const midProfit = 0.5 * (profitMin + profitMax);
          if (!(profitMin >= MIN_PROFIT_E)) continue;

          const g1 = computeGoldMetrics(snap, itemId, recvMin, recvMax, costE, itemE);
          const g2 = computeGoldMetrics(snap, outId, sellRecvMin, sellRecvMax, sellRecvMax * outE, outE);
          const goldMin = g1.gold_min + g2.gold_min;
          const goldMax = g1.gold_max + g2.gold_max;
          if (goldMax > SINGLE_ORDER_GOLD_SOFT_CAP && recvMin > 1) continue;
          const goldWeight = Math.round((0.55 * g1.gold_weight + 0.45 * g2.gold_weight) * 10) / 10;
          const goldLevel = goldWeight <= 36 ? "省金" : goldWeight <= 64 ? "适中" : "费金";
          const estWaitMin = Math.round(clip(15, 200, 60 * (recvMax / Math.max(0.2, 0.12 * effHourly)) * 1.5));
          const minAct = Math.min(inBand.active_ratio, outBand.active_ratio);
          const fillProb = clip(0.35, 0.92, minAct * 0.9);
          const score =
            (45 * Math.log1p(Math.max(0, midProfit))) / Math.log1p(120) +
            22 * fillProb +
            23 * (1 - goldWeight / 100) +
            10 * Math.exp(-estWaitMin / 90);
          const meta = itemMeta(snap, itemId);
          const inSym = CORE_LABELS[inKey];
          const outSym = CORE_LABELS[outKey];
          candidates.push({
            id: `cross:${inKey}:${outKey}:${itemId}`,
            strategy: "cross_route",
            strategy_label: `跨币套利 ${inSym}→${outSym}`,
            item_id: itemId,
            item_name_sc: meta.name_sc,
            item_name_en: meta.name_en,
            category_sc: meta.category_sc,
            pay_currency_id: inId,
            pay_currency_key: inKey,
            pay_symbol: inSym,
            pay_qty: payQty,
            recv_currency_id: itemId,
            recv_name_sc: meta.name_sc,
            recv_qty_min: recvMin,
            recv_qty_max: recvMax,
            buy_price_lo: Number(buyLo.toFixed(4)),
            buy_price_hi: Number(buyHi.toFixed(4)),
            target_sell_currency_id: outId,
            target_sell_symbol: outSym,
            target_sell_price_lo: Number(sellLo.toFixed(4)),
            target_sell_price_hi: Number(sellHi.toFixed(4)),
            sell_recv_min: sellRecvMin,
            sell_recv_max: sellRecvMax,
            entry_cost_e: Number(costE.toFixed(1)),
            est_profit_e_min: Number(profitMin.toFixed(1)),
            est_profit_e_max: Number(profitMax.toFixed(1)),
            gold_min: goldMin,
            gold_max: goldMax,
            gold_weight: goldWeight,
            gold_level: goldLevel,
            est_wait_minutes: estWaitMin,
            score: Number(score.toFixed(2)),
          });
        }
      }
    }

    // Strategy 3: 24h mean-reversion dip hold
    for (const sig of snap.dip_signals_24 || []) {
      const baseKey = sig.base_key;
      const avail = Math.max(0, Math.floor(availWallet[baseKey] || 0));
      if (avail < 1 || busyItems.has(sig.item_id)) continue;
      const baseId = sig.base_id;
      const baseSym = CORE_LABELS[baseKey];
      const baseE = rateByKey(snap, baseKey);
      if (sig.p_now * baseE < 1.0) continue;

      const buyLo = sig.p_now * 0.97;
      const buyHi = sig.p_now * 1.01;
      const direct = findBand(snap, sig.item_id, baseId);
      if (!direct || direct.active_ratio < .65 || direct.bid_support_ratio < .55 || direct.trend_pct < -10) continue;
      const sellLo = direct.sell_lo;
      const sellHi = Math.max(sellLo, sig.med_24 * 0.99);

      let payQty = choosePayQty(avail, buyHi, sig.hourly_rate_x, baseE);
      if (payQty < 1) continue;
      const recvMin = Math.floor(payQty / buyHi);
      if (recvMin < 1) continue;
      let recvMax = Math.max(recvMin, Math.floor(payQty / buyLo));
      const actualPayHi = Math.ceil(recvMin * buyHi);
      if (actualPayHi < payQty && actualPayHi >= 1) {
        payQty = actualPayHi;
        recvMax = Math.max(recvMin, Math.floor(payQty / buyLo));
      }
      const sellRecvMin = Math.floor(recvMin * sellLo);
      const sellRecvMax = Math.floor(recvMax * sellHi);
      const costE = payQty * baseE;
      const profitMin = (sellRecvMin - payQty) * baseE;
      const profitMax = (sellRecvMax - payQty) * baseE;
      const midProfit = 0.5 * (profitMin + profitMax);
      if (!(profitMin >= MIN_PROFIT_E)) continue;

      const g1 = computeGoldMetrics(snap, sig.item_id, recvMin, recvMax, costE, sig.p_now * baseE);
      const g2 = computeGoldMetrics(snap, baseId, Math.max(1, sellRecvMin), Math.max(1, sellRecvMax), Math.max(1, sellRecvMax * baseE), baseE);
      if (g1.gold_max + g2.gold_max > SINGLE_ORDER_GOLD_SOFT_CAP && recvMin > 1) continue;
      const goldWeight = Math.round((0.55 * g1.gold_weight + 0.45 * g2.gold_weight) * 10) / 10;
      const goldLevel = goldWeight <= 36 ? "省金" : goldWeight <= 64 ? "适中" : "费金";
      const score =
        (42 * Math.log1p(Math.max(0, midProfit))) / Math.log1p(120) +
        22 * sig.active_ratio +
        20 * (1 - goldWeight / 100) +
        6;
      const meta = itemMeta(snap, sig.item_id);
      candidates.push({
        id: `dip:${baseKey}:${sig.item_id}`,
        strategy: "dip_hold",
        strategy_label: "超跌低吸",
        item_id: sig.item_id,
        item_name_sc: meta.name_sc,
        item_name_en: meta.name_en,
        category_sc: meta.category_sc,
        pay_currency_id: baseId,
        pay_currency_key: baseKey,
        pay_symbol: baseSym,
        pay_qty: payQty,
        recv_currency_id: sig.item_id,
        recv_name_sc: meta.name_sc,
        recv_qty_min: recvMin,
        recv_qty_max: recvMax,
        buy_price_lo: Number(buyLo.toFixed(4)),
        buy_price_hi: Number(buyHi.toFixed(4)),
        target_sell_currency_id: baseId,
        target_sell_symbol: baseSym,
        target_sell_price_lo: Number(sellLo.toFixed(4)),
        target_sell_price_hi: Number(sellHi.toFixed(4)),
        sell_recv_min: sellRecvMin,
        sell_recv_max: sellRecvMax,
        entry_cost_e: Number(costE.toFixed(1)),
        est_profit_e_min: Number(profitMin.toFixed(1)),
        est_profit_e_max: Number(profitMax.toFixed(1)),
        gold_min: g1.gold_min + g2.gold_min,
        gold_max: g1.gold_max + g2.gold_max,
        gold_weight: goldWeight,
        gold_level: goldLevel,
        est_wait_minutes: 120,
        score: Number(score.toFixed(2)),
      });
    }

    candidates.sort((a, b) => b.est_profit_e_min - a.est_profit_e_min || b.score - a.score || a.gold_weight - b.gold_weight || a.est_wait_minutes - b.est_wait_minutes);
    const picked = [];
    const seen = new Set();
    const orderedKeys = [...CORE_KEYS].sort((a, b) => (activeByKey[a] - activeByKey[b]) || (CORE_KEYS.indexOf(a) - CORE_KEYS.indexOf(b)));

    for (const key of orderedKeys) {
      if (picked.length >= limit) break;
      if (Math.floor(availWallet[key] || 0) < 1) continue;
      const match = candidates.find((c) => c.pay_currency_key === key && !seen.has(c.item_id));
      if (match) {
        seen.add(match.item_id);
        picked.push(match);
      }
    }
    for (const c of candidates) {
      if (picked.length >= limit) break;
      if (seen.has(c.item_id)) continue;
      seen.add(c.item_id);
      picked.push(c);
    }
    picked.sort((a, b) => b.est_profit_e_min - a.est_profit_e_min || b.score - a.score || a.gold_weight - b.gold_weight || a.est_wait_minutes - b.est_wait_minutes);
    return [picked, picked.length ? "none" : "no_opportunity"];
  }

  function diagnoseOrders(snap, orders, tsNow) {
    const cids = snap.core_ids || {};
    return orders.map((o) => {
      const d = { ...o };
      d.pay_name_sc = itemMeta(snap, d.pay_currency_id).name_sc;
      d.pay_symbol = shortSymbol(snap, d.pay_currency_id);
      d.recv_name_sc = itemMeta(snap, d.recv_currency_id).name_sc;
      d.recv_symbol = shortSymbol(snap, d.recv_currency_id);
      d.target_sell_symbol = d.target_sell_currency_id ? shortSymbol(snap, d.target_sell_currency_id) : "";
      const ageMin = Math.max(0, (tsNow - Number(d.updated_at || d.created_at || tsNow)) / 60);
      d.age_minutes = Number(ageMin.toFixed(1));
      d.advice_code = "none";
      d.advice_label = "";
      d.advice_reason = "";

      if (d.status === "holding") {
        const targetQ = d.target_sell_currency_id || cids.exalted;
        const qSym = shortSymbol(snap, targetQ);
        const qE = rateById(snap, targetQ);
        const band = findBand(snap, d.pay_currency_id, targetQ);
        let sellLo, sellHi;
        if (band) {
          sellLo = band.sell_lo;
          sellHi = Math.max(sellLo * 1.02, band.sell_hi);
        } else {
          const fbE = Number(itemMeta(snap, d.pay_currency_id).price_e || 0);
          const fbQ = fbE > 0 ? fbE / Math.max(1e-9, qE) : Number(d.target_sell_price_lo || 0);
          sellLo = Math.max(0, fbQ * 0.97);
          sellHi = Math.max(sellLo, fbQ * 1.03);
        }
        const qtyMin = Math.floor(d.pay_qty);
        const qtyMax = qtyMin + Math.floor(d.bonus_pay_qty || 0);
        const recvMin = Math.floor(qtyMin * sellLo);
        const recvMax = Math.floor(qtyMax * sellHi);
        const costE = Number(d.entry_cost_e || 0);
        const g2 = computeGoldMetrics(snap, targetQ, Math.max(1, recvMin), Math.max(1, recvMax), Math.max(1, recvMax * qE), qE);
        d.live_sell_currency_id = targetQ;
        d.live_sell_symbol = qSym;
        d.live_sell_price_lo = Number(sellLo.toFixed(4));
        d.live_sell_price_hi = Number(sellHi.toFixed(4));
        d.live_sell_recv_min = Math.max(0, recvMin);
        d.live_sell_recv_max = Math.max(0, recvMax);
        d.live_pnl_e_min = Number((recvMin * qE - costE).toFixed(1));
        d.live_pnl_e_max = Number((recvMax * qE - costE).toFixed(1));
        d.live_gold_min = g2.gold_min;
        d.live_gold_max = g2.gold_max;
        d.live_gold_weight = g2.gold_weight;
        d.live_gold_level = g2.gold_level;
        d.advice_code = "place_sell";
        d.advice_label = "待挂卖单";
      } else if (d.status === "placed") {
        const estWait = Number(d.est_wait_minutes || 30);
        const staleLimit = Math.max(45, estWait * 1.8);
        let drifted = false;
        let driftMsg = "";
        const buy = Number(d.leg) === 1;
        const band = buy ? findBand(snap, d.recv_currency_id, d.pay_currency_id)
          : findBand(snap, d.pay_currency_id, d.recv_currency_id);
        if (buy) {
          if (band && d.ref_price_hi > 0) {
            if (band.p_last > d.ref_price_hi * 1.12) {
              drifted = true;
              driftMsg = `市场均价（${fmtRate(band.p_last)}）已高于挂单上限（${fmtRate(d.ref_price_hi)}）。`;
            } else if (d.ref_price_lo && band.p_last < d.ref_price_lo * 0.85) {
              drifted = true;
              driftMsg = `市场均价（${fmtRate(band.p_last)}）已跌破区间下沿（${fmtRate(d.ref_price_lo)}）。`;
            }
          }
        } else {
          if (band && d.ref_price_lo > 0 && band.p_last < d.ref_price_lo * 0.88) {
            drifted = true;
            driftMsg = `市场均价（${fmtRate(band.p_last)}）已低于卖出下沿（${fmtRate(d.ref_price_lo)}）。`;
          }
        }
        // Only a newly closed hour for this pair can invalidate the original quote.
        const placedAt = Number(d.updated_at || d.created_at || tsNow);
        const closedAt = Number(band?.last_trade_hour) + 3600;
        if (drifted && placedAt < closedAt && closedAt <= tsNow) {
          d.advice_code = "cancel_drifted";
          d.advice_label = "建议撤单关闭";
          d.advice_reason = driftMsg;
        } else if (ageMin >= staleLimit) {
          d.advice_code = "cancel_stale";
          d.advice_label = "挂单超时，建议撤单关闭";
          d.advice_reason = `已挂 ${Math.floor(ageMin)} 分钟（超过 ${Math.floor(staleLimit)} 分钟）。`;
        } else {
          d.advice_code = "wait";
          d.advice_label = "等待中";
        }
      }
      return d;
    });
  }

  function summarizeRound(snap, roundRow, diagnosedOrders, actualWallet = null) {
    const r = snap.rates_e || { divine: 250, chaos: 15, exalted: 1 };
    const cids = snap.core_ids || {};
    const valE = (d, c, e) => d * r.divine + c * r.chaos + e;

    const startD = safeInt(roundRow.start_d), startC = safeInt(roundRow.start_c), startE = safeInt(roundRow.start_e);
    const availD = safeInt(roundRow.avail_d), availC = safeInt(roundRow.avail_c), availE = safeInt(roundRow.avail_e);
    const bonusD = safeInt(roundRow.realized_bonus_d), bonusC = safeInt(roundRow.realized_bonus_c), bonusE = safeInt(roundRow.realized_bonus_e);
    const startValueENow = valE(startD, startC, startE);

    let lockedD = 0, lockedC = 0, lockedE = 0;
    let holdMin = 0, holdMax = 0;
    let goldMin = 0, goldMax = 0;
    let placedCount = 0, holdingCount = 0, filledLegs = 0, cancelledLegs = 0, alertCount = 0;

    for (const o of diagnosedOrders) {
      if (o.status === "placed" || o.status === "filled" || o.status === "cancelled") {
        goldMin += safeInt(o.gold_min);
        goldMax += safeInt(o.gold_max);
      }
      if (o.status === "placed") {
        placedCount += 1;
        if (o.advice_code === "cancel_stale" || o.advice_code === "cancel_drifted") alertCount += 1;
        if (Number(o.leg) === 1) {
          if (o.pay_currency_id === cids.divine) lockedD += safeInt(o.pay_qty);
          else if (o.pay_currency_id === cids.chaos) lockedC += safeInt(o.pay_qty);
          else if (o.pay_currency_id === cids.exalted) lockedE += safeInt(o.pay_qty);
        } else {
          const pxE = Number(itemMeta(snap, o.pay_currency_id).price_e || 0);
          holdMin += safeInt(o.pay_qty) * pxE;
          holdMax += (safeInt(o.pay_qty) + safeInt(o.bonus_pay_qty)) * pxE;
        }
      } else if (o.status === "holding") {
        holdingCount += 1;
        alertCount += 1;
        if (o.live_sell_recv_min !== undefined && o.live_sell_currency_id) {
          const qE = rateById(snap, o.live_sell_currency_id);
          holdMin += safeInt(o.live_sell_recv_min) * qE;
          holdMax += safeInt(o.live_sell_recv_max) * qE;
        }
      } else if (o.status === "filled") {
        filledLegs += 1;
      } else if (o.status === "cancelled") {
        cancelledLegs += 1;
      }
    }

    const endDMin = availD + lockedD, endCMin = availC + lockedC, endEMin = availE + lockedE;
    const endDMax = endDMin + bonusD, endCMax = endCMin + bonusC, endEMax = endEMin + bonusE;
    let netMin = valE(endDMin, endCMin, endEMin) + holdMin - startValueENow;
    let netMax = valE(endDMax, endCMax, endEMax) + holdMax - startValueENow;
    if (netMax < netMin) [netMin, netMax] = [netMax, netMin];

    const out = {
      start_wallet: { d: startD, c: startC, e: startE },
      avail_wallet: { d: availD, c: availC, e: availE },
      locked_wallet: { d: lockedD, c: lockedC, e: lockedE },
      holding_value_e_min: Number(holdMin.toFixed(1)),
      holding_value_e_max: Number(holdMax.toFixed(1)),
      net_profit_e_min: Number(netMin.toFixed(1)),
      net_profit_e_max: Number(netMax.toFixed(1)),
      gold_min: goldMin,
      gold_max: goldMax,
      placed_count: placedCount,
      holding_count: holdingCount,
      filled_legs: filledLegs,
      cancelled_legs: cancelledLegs,
      alert_count: alertCount,
      rates_e: r,
    };
    if (actualWallet) {
      const ad = safeInt(actualWallet.d), ac = safeInt(actualWallet.c), ae = safeInt(actualWallet.e);
      out.actual_end_wallet = { d: ad, c: ac, e: ae };
      out.actual_net_profit_e = Number((valE(ad, ac, ae) - startValueENow).toFixed(1));
    }
    return out;
  }

  // Storage wrapper (uses localStorage in browser, injectable map for Node tests)
  function createStore(storageApi) {
    const ls = storageApi || root.localStorage;
    function loadAll() {
      try {
        const raw = ls.getItem(STORAGE_KEY);
        if (!raw) return { nextRoundId: 1, nextOrderId: 1, byLeague: {} };
        const parsed = JSON.parse(raw);
        return {
          nextRoundId: parsed.nextRoundId || 1,
          nextOrderId: parsed.nextOrderId || 1,
          byLeague: parsed.byLeague || {},
        };
      } catch {
        return { nextRoundId: 1, nextOrderId: 1, byLeague: {} };
      }
    }
    function saveAll(db) {
      ls.setItem(STORAGE_KEY, JSON.stringify(db));
    }
    function ensureLeague(db, league) {
      if (!db.byLeague[league]) db.byLeague[league] = { active_round: null, orders: [], past_rounds: [] };
      return db.byLeague[league];
    }

    function walletCols(snap, cid) {
      const k = baseKeyFor(snap, cid);
      if (k === "divine") return ["avail_d", "realized_bonus_d"];
      if (k === "chaos") return ["avail_c", "realized_bonus_c"];
      if (k === "exalted") return ["avail_e", "realized_bonus_e"];
      return [null, null];
    }

    function buildPayload(snap, tsOverride) {
      const tsNow = nowSec(tsOverride);
      const db = loadAll();
      const lg = ensureLeague(db, snap.league);
      const active = lg.active_round;
      const roundOrders = active ? lg.orders.filter((o) => o.round_id === active.id).sort((a, b) => b.id - a.id) : [];
      const diagnosed = active ? diagnoseOrders(snap, roundOrders, tsNow) : [];
      const activeOrders = diagnosed.filter((o) => o.status === "placed" || o.status === "holding");
      const closedOrders = diagnosed.filter((o) => o.status === "filled" || o.status === "cancelled");
      const prio = { cancel_drifted: 0, cancel_stale: 1, place_sell: 2, wait: 3 };
      activeOrders.sort((a, b) => (prio[a.advice_code] ?? 9) - (prio[b.advice_code] ?? 9) || b.id - a.id);

      let recs = [];
      let recEmptyReason = "none";
      let summary = null;
      if (active) {
        [recs, recEmptyReason] = evaluateRecommendations(
          snap,
          { divine: active.avail_d, chaos: active.avail_c, exalted: active.avail_e },
          activeOrders,
          closedOrders,
          tsNow,
          5
        );
        summary = summarizeRound(snap, active, diagnosed);
      }

      return {
        ok: true,
        mode: "static",
        league: snap.league,
        range: snap.range,
        rates_e: snap.rates_e,
        latest_hour_ts: snap.latest_hour_ts,
        background_sync: { running: true, is_syncing: false, last_error: "" },
        active_round: active,
        summary,
        active_orders: activeOrders,
        closed_orders: closedOrders,
        recommendations: recs,
        rec_empty_reason: recEmptyReason,
        past_rounds: lg.past_rounds.slice(0, 10),
      };
    }

    return {
      getCurrentPayload: buildPayload,
      startRound(snap, body, tsOverride) {
        const d = safeInt(body.d), c = safeInt(body.c), e = safeInt(body.e);
        if (d + c + e <= 0) throw new Error("请至少填写一种可交易仓位（D / C / E 合计需大于 0）。");
        const db = loadAll();
        const lg = ensureLeague(db, snap.league);
        if (lg.active_round) throw new Error("当前已有进行中的轮次，请先结束本轮再开启新一轮。");
        const tsNow = nowSec(tsOverride);
        lg.active_round = {
          id: db.nextRoundId++,
          league: snap.league,
          status: "active",
          started_at: tsNow,
          ended_at: null,
          start_d: d, start_c: c, start_e: e,
          avail_d: d, avail_c: c, avail_e: e,
          realized_bonus_d: 0, realized_bonus_c: 0, realized_bonus_e: 0,
          start_rates: { ...snap.rates_e },
        };
        saveAll(db);
        return buildPayload(snap, tsNow);
      },
      updateWallet(snap, body, tsOverride) {
        const db = loadAll();
        const lg = ensureLeague(db, snap.league);
        if (!lg.active_round) throw new Error("当前没有进行中的轮次。");
        if ("avail_d" in body) lg.active_round.avail_d = safeInt(body.avail_d);
        if ("avail_c" in body) lg.active_round.avail_c = safeInt(body.avail_c);
        if ("avail_e" in body) lg.active_round.avail_e = safeInt(body.avail_e);
        saveAll(db);
        return buildPayload(snap, tsOverride);
      },
      placeOrder(snap, body, tsOverride) {
        const db = loadAll();
        const lg = ensureLeague(db, snap.league);
        const active = lg.active_round;
        if (!active) throw new Error("请先输入仓位开启本轮交易。");
        const payQty = safeInt(body.pay_qty);
        const recvMin = safeInt(body.recv_qty_min);
        const recvMax = Math.max(recvMin, safeInt(body.recv_qty_max, recvMin));
        const [availCol] = walletCols(snap, body.pay_currency_id);
        if (!availCol || payQty < 1 || recvMin < 1) throw new Error("订单参数不完整。");
        if (payQty > active[availCol]) throw new Error(`可用仓位不足（当前可用 ${active[availCol]}）。`);
        const payE = rateById(snap, body.pay_currency_id);
        const costE = Number(body.entry_cost_e || payQty * payE);
        const g1 = computeGoldMetrics(snap, body.recv_currency_id, recvMin, recvMax, costE, costE / Math.max(1, 0.5 * (recvMin + recvMax)));
        const tsNow = nowSec(tsOverride);
        active[availCol] -= payQty;
        lg.orders.push({
          id: db.nextOrderId++,
          round_id: active.id,
          parent_order_id: null,
          leg: 1,
          strategy: body.strategy || "interval_flip",
          status: "placed",
          pay_currency_id: body.pay_currency_id,
          pay_qty: payQty,
          bonus_pay_qty: 0,
          recv_currency_id: body.recv_currency_id,
          recv_qty_min: recvMin,
          recv_qty_max: recvMax,
          target_sell_currency_id: body.target_sell_currency_id || body.pay_currency_id,
          target_sell_price_lo: body.target_sell_price_lo,
          target_sell_price_hi: body.target_sell_price_hi,
          est_profit_e_min: Number(body.est_profit_e_min || 0),
          est_profit_e_max: Number(body.est_profit_e_max || 0),
          gold_min: g1.gold_min,
          gold_max: g1.gold_max,
          gold_weight: Number(body.gold_weight || g1.gold_weight),
          est_wait_minutes: Number(body.est_wait_minutes || 30),
          entry_cost_e: costE,
          ref_price_lo: body.buy_price_lo,
          ref_price_hi: body.buy_price_hi,
          created_at: tsNow,
          updated_at: tsNow,
          closed_at: null,
        });
        saveAll(db);
        return buildPayload(snap, tsNow);
      },
      actOrder(snap, body, tsOverride) {
        const db = loadAll();
        const lg = ensureLeague(db, snap.league);
        const active = lg.active_round;
        if (!active) throw new Error("所属轮次已结束。");
        const order = lg.orders.find((o) => o.id === Number(body.order_id) && o.round_id === active.id);
        if (!order) throw new Error("订单不存在。");
        const action = body.action;
        const tsNow = nowSec(tsOverride);
        const cids = snap.core_ids || {};

        const manual = body.actual_pay !== undefined || body.actual_recv !== undefined;
        const buy = Number(order.leg) === 1;
        const pay = body.actual_pay, recv = body.actual_recv;
        const currency = body.sell_currency_id || order.recv_currency_id;
        if (manual) {
          if (![pay, recv].every(n => Number.isSafeInteger(n) && n > 0) || pay > order.pay_qty)
            throw new Error("请输入有效的实际支付和收到数量");
          if (!buy && (!Object.values(cids).includes(currency) ||
              (order.status === "placed" && order.recv_currency_id !== currency)))
            throw new Error("卖出币种与订单不符");
          if (body.expected_qty !== order.pay_qty || body.expected_status !== order.status)
            throw new Error("订单已变化，请重新确认");
        }
        if (action === "fill" && manual) {
          const remaining = order.pay_qty - pay;
          const cost = order.entry_cost_e * pay / order.pay_qty;
          if (buy) {
            const [col] = walletCols(snap, order.pay_currency_id);
            active[col] += remaining;
          } else {
            if (remaining) lg.orders.push({ ...order, id: db.nextOrderId++, status: "holding",
              pay_qty: remaining, bonus_pay_qty: 0, entry_cost_e: order.entry_cost_e - cost,
              recv_qty_min: 0, recv_qty_max: 0, gold_min: 0, gold_max: 0,
              closed_at: null, created_at: tsNow, updated_at: tsNow });
            order.recv_currency_id = currency;
            order.target_sell_currency_id = currency;
            order.est_profit_e_min = order.est_profit_e_max = recv * rateById(snap, currency) - cost;
          }
          Object.assign(order, { pay_qty: pay, bonus_pay_qty: 0, recv_qty_min: recv, recv_qty_max: recv, entry_cost_e: cost });
        }

        if (action === "place_sell") {
          if (order.status !== "holding") throw new Error("只有待售持仓可以标记为已挂卖单。");
          const diag = diagnoseOrders(snap, [order], tsNow)[0];
          if (manual && pay !== order.pay_qty) throw new Error("挂单数量与持仓不符");
          const sellCid = manual ? currency : diag.live_sell_currency_id || cids.exalted;
          const rMin = manual ? recv : Math.max(1, safeInt(diag.live_sell_recv_min, 1));
          const rMax = manual ? recv : Math.max(rMin, safeInt(diag.live_sell_recv_max, rMin));
          const qE = rateById(snap, sellCid);
          const g2 = computeGoldMetrics(snap, sellCid, rMin, rMax, Math.max(1, rMax * qE), qE);
          order.status = "placed";
          order.recv_currency_id = sellCid;
          order.recv_qty_min = rMin;
          order.recv_qty_max = rMax;
          order.target_sell_currency_id = sellCid;
          if (manual) {
            order.target_sell_price_lo = order.target_sell_price_hi = recv / pay;
            order.est_profit_e_min = order.est_profit_e_max = recv * qE - order.entry_cost_e;
          }
          order.ref_price_lo = manual ? recv / pay : diag.live_sell_price_lo;
          order.ref_price_hi = manual ? recv / pay : diag.live_sell_price_hi;
          order.gold_min = safeInt(order.gold_min) + g2.gold_min;
          order.gold_max = safeInt(order.gold_max) + g2.gold_max;
          order.gold_weight = g2.gold_weight;
          order.updated_at = tsNow;
        } else if (action === "cancel") {
          if (order.status !== "placed") throw new Error("只有挂单中的订单可以撤单。");
          if (Number(order.leg) === 1) {
            const [availCol] = walletCols(snap, order.pay_currency_id);
            if (availCol) active[availCol] += safeInt(order.pay_qty);
            order.status = "cancelled";
            order.closed_at = tsNow;
            order.updated_at = tsNow;
          } else {
            // Leg 2 cancellation returns intermediate item to holding (not E!) and keeps sunk gold.
            order.status = "holding";
            order.closed_at = null;
            order.updated_at = tsNow;
          }
        } else if (action === "abandon") {
          if (order.status !== "holding") throw new Error("只有待售持仓可以移出跟踪。");
          order.status = "cancelled";
          order.closed_at = tsNow;
          order.updated_at = tsNow;
        } else if (action === "fill") {
          if (order.status !== "placed" && order.status !== "holding") throw new Error("该订单已关闭。");
          if (Number(order.leg) === 1) {
            order.status = "filled";
            order.closed_at = tsNow;
            order.updated_at = tsNow;
            const [recvCol, bonusCol] = walletCols(snap, order.recv_currency_id);
            if (recvCol && bonusCol) {
              active[recvCol] += safeInt(order.recv_qty_min);
              active[bonusCol] += Math.max(0, safeInt(order.recv_qty_max) - safeInt(order.recv_qty_min));
            } else {
              const qMin = safeInt(order.recv_qty_min);
              const bonusQty = Math.max(0, safeInt(order.recv_qty_max) - qMin);
              const sellTarget = order.target_sell_currency_id || cids.exalted;
              lg.orders.push({
                id: db.nextOrderId++,
                round_id: active.id,
                parent_order_id: order.id,
                leg: 2,
                strategy: order.strategy,
                status: "holding",
                pay_currency_id: order.recv_currency_id,
                pay_qty: qMin,
                bonus_pay_qty: bonusQty,
                recv_currency_id: sellTarget,
                recv_qty_min: 0,
                recv_qty_max: 0,
                target_sell_currency_id: sellTarget,
                target_sell_price_lo: order.target_sell_price_lo,
                target_sell_price_hi: order.target_sell_price_hi,
                est_profit_e_min: order.est_profit_e_min,
                est_profit_e_max: order.est_profit_e_max,
                gold_min: 0,
                gold_max: 0,
                gold_weight: order.gold_weight,
                est_wait_minutes: order.est_wait_minutes,
                entry_cost_e: order.entry_cost_e,
                ref_price_lo: order.target_sell_price_lo,
                ref_price_hi: order.target_sell_price_hi,
                created_at: tsNow,
                updated_at: tsNow,
                closed_at: null,
              });
            }
          } else {
            let recvCid = order.recv_currency_id;
            let rMin = safeInt(order.recv_qty_min);
            let rMax = safeInt(order.recv_qty_max);
            if (!manual && (order.status === "holding" || rMin <= 0)) {
              const diag = diagnoseOrders(snap, [order], tsNow)[0];
              recvCid = diag.live_sell_currency_id || recvCid;
              rMin = Math.max(0, safeInt(diag.live_sell_recv_min));
              rMax = Math.max(rMin, safeInt(diag.live_sell_recv_max, rMin));
            }
            order.status = "filled";
            order.recv_currency_id = recvCid;
            order.recv_qty_min = rMin;
            order.recv_qty_max = rMax;
            order.closed_at = tsNow;
            order.updated_at = tsNow;
            const [recvCol, bonusCol] = walletCols(snap, recvCid);
            if (recvCol && bonusCol) {
              active[recvCol] += rMin;
              active[bonusCol] += Math.max(0, rMax - rMin);
            }
          }
        }
        saveAll(db);
        return buildPayload(snap, tsNow);
      },
      endRound(snap, body, tsOverride) {
        const db = loadAll();
        const lg = ensureLeague(db, snap.league);
        const active = lg.active_round;
        if (!active) throw new Error("当前没有进行中的轮次。");
        const tsNow = nowSec(tsOverride);
        const roundOrders = lg.orders.filter((o) => o.round_id === active.id);
        for (const o of roundOrders) {
          if (o.status === "placed") {
            if (Number(o.leg) === 1) {
              const [col] = walletCols(snap, o.pay_currency_id);
              if (col) active[col] += safeInt(o.pay_qty);
              o.status = "cancelled";
              o.closed_at = tsNow;
              o.updated_at = tsNow;
            } else {
              o.status = "holding";
              o.updated_at = tsNow;
            }
          }
        }
        const diag = diagnoseOrders(snap, roundOrders, tsNow);
        const hasActual = ["actual_d", "actual_c", "actual_e"].some((k) => body && body[k] !== undefined && body[k] !== "" && body[k] !== null);
        const actual = hasActual ? { d: safeInt(body.actual_d), c: safeInt(body.actual_c), e: safeInt(body.actual_e) } : null;
        const endSummary = summarizeRound(snap, active, diag, actual);
        const endedRound = { ...active, status: "ended", ended_at: tsNow, end_summary: endSummary };
        lg.past_rounds.unshift(endedRound);
        lg.active_round = null;
        saveAll(db);
        const payload = buildPayload(snap, tsNow);
        payload.ended_round = endedRound;
        return payload;
      },
      clearPastRounds(snap, tsOverride) {
        const db = loadAll();
        const lg = ensureLeague(db, snap.league);
        const count = lg.past_rounds.length;
        const endedIds = new Set(lg.past_rounds.map((r) => r.id));
        lg.past_rounds = [];
        lg.orders = lg.orders.filter((o) => !endedIds.has(o.round_id));
        saveAll(db);
        const payload = buildPayload(snap, tsOverride);
        payload.cleared_rounds = count;
        return payload;
      },
    };
  }

  const api = { sellQuotes, createStore, evaluateRecommendations, diagnoseOrders, summarizeRound, computeGoldMetrics };
  root.POE2Engine = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
