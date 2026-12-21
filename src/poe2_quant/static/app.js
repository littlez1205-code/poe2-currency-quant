(() => {
  const state = {
    data: null,
    pollTimer: null,
    busy: false,
    lastFingerprint: "",
    clearConfirmTimer: null,
    clearArmed: false,
    mode: "detecting", // "api" | "static"
    snapshot: null,
    snapshotFetchedAt: 0,
    pairHistory: null,
    localStore: null,
  };

  function isLikelyStaticHost() {
    const h = window.location.hostname || "";
    return h.endsWith("github.io") || window.location.protocol === "file:";
  }

  async function ensureStaticSnapshot(force = false) {
    const nowMs = Date.now();
    if (!force && state.snapshot && nowMs - state.snapshotFetchedAt < 55000) {
      return state.snapshot;
    }
    const bucket = nowMs;
    if (state.snapshot) {
      const version = await fetch(`./data/version.json?v=${bucket}`, { cache: "no-store", signal: AbortSignal.timeout(10000) });
      if (version.ok && await version.json() === state.snapshot.generated_at) {
        state.snapshotFetchedAt = nowMs;
        return state.snapshot;
      }
    }
    const resp = await fetch(`./data/market_snapshot.json?v=${bucket}`, { cache: "no-store", signal: AbortSignal.timeout(20000) });
    if (!resp.ok) throw new Error(`静态行情快照加载失败 (${resp.status})`);
    const next = await resp.json();
    if (!next.range?.max_hour_ts || next.generated_at < state.snapshot?.generated_at) {
      throw new Error("行情缺失或版本回退");
    }
    state.snapshot = next;
    state.pairHistory = null;
    state.snapshotFetchedAt = nowMs;
    if (!state.localStore && window.POE2Engine) {
      state.localStore = window.POE2Engine.createStore();
    }
    return state.snapshot;
  }

  async function ensurePairHistory() {
    if (state.pairHistory) return state.pairHistory;
    const bucket = state.snapshot?.generated_at || Date.now();
    const resp = await fetch(`./data/pair_history.json?v=${bucket}`);
    if (!resp.ok) throw new Error(`历史走势加载失败 (${resp.status})`);
    state.pairHistory = await resp.json();
    return state.pairHistory;
  }

  function localBaseKeyFor(snap, cid) {
    const cids = snap?.core_ids || {};
    if (cid === cids.divine) return "divine";
    if (cid === cids.chaos) return "chaos";
    if (cid === cids.exalted) return "exalted";
    return cid;
  }

  const $ = (id) => document.getElementById(id);

  function fmtNum(v, digits = 2) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    return Number(v).toLocaleString("zh-CN", { minimumFractionDigits: 0, maximumFractionDigits: digits });
  }

  function fmtInt(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    return Math.round(Number(v)).toLocaleString("zh-CN");
  }

  function fmtSigned(v, digits = 1) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    const n = Number(v);
    return `${n > 0 ? "+" : ""}${fmtNum(n, digits)}`;
  }

  function fmtRange(lo, hi, unit = "", signed = false) {
    const f = signed ? fmtSigned : (v) => fmtNum(v, 1);
    if (Math.abs(Number(lo) - Number(hi)) < 0.05) return `${f(lo)}${unit}`;
    return `${f(lo)} ~ ${f(hi)}${unit}`;
  }

  function fmtIntRange(lo, hi, unit = "") {
    if (Math.round(Number(lo)) === Math.round(Number(hi))) return `${fmtInt(lo)}${unit}`;
    return `${fmtInt(lo)} ~ ${fmtInt(hi)}${unit}`;
  }

  function fmtWalletPlain(w) {
    if (!w) return "--";
    return `${fmtInt(w.d)} D / ${fmtInt(w.c)} C / ${fmtInt(w.e)} E`;
  }

  function fmtShortGold(g) {
    const n = Number(g || 0);
    if (n >= 10000) return `${(n / 10000).toFixed(n >= 100000 ? 0 : 1)}万金`;
    if (n >= 1000) return `${(n / 1000).toFixed(1)}k金`;
    return `${Math.round(n)}金`;
  }

  function fmtGoldRange(lo, hi) {
    if (Math.round(Number(lo)) === Math.round(Number(hi))) return fmtShortGold(lo);
    return `${fmtShortGold(lo)}~${fmtShortGold(hi)}`;
  }

  function fmtHour(ts) {
    if (!ts) return "--";
    const d = new Date(ts * 1000);
    return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:00`;
  }

  function fmtTime(ts) {
    if (!ts) return "--";
    const d = new Date(ts * 1000);
    return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  }

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg, ms = 2600) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add("hidden"), ms);
  }

  function goldChipClass(level) {
    if (level === "省金") return "chip-ok";
    if (level === "费金") return "chip-warn";
    return "chip-gold";
  }

  function pnlClass(lo, hi) {
    if (Number(lo) >= 0) return "pnl-pos";
    if (Number(hi) < 0) return "pnl-neg";
    return "";
  }

  // Use the quantities actually shown, including integer rounding on each leg.
  function unitPrice(pay, min, max, symbol, sell = false) {
    if (!(pay > 0 && min > 0 && max >= min)) return "";
    const lo = sell ? min / pay : pay / max;
    const hi = sell ? max / pay : pay / min;
    const format = n => n.toLocaleString("zh-CN", { maximumSignificantDigits: 6 });
    const price = lo === hi ? format(lo) : format(lo) + " ~ " + format(hi);
    return `<div class="unit-price">每 1 个${sell ? "卖出可收" : "买入需付"} ≈ ${price} ${esc(symbol)}</div>`;
  }

  function shortRate(lo, hi, sym) {
    const d = Math.max(lo, hi) >= 10 ? 2 : Math.max(lo, hi) >= 1 ? 3 : 4;
    if (Math.abs(lo - hi) < 1e-4) return `${fmtNum(lo, d)} ${sym}`;
    return `${fmtNum(lo, d)} ~ ${fmtNum(hi, d)} ${sym}`;
  }

  function isCoreSymbol(sym) {
    return sym === "D" || sym === "C" || sym === "E";
  }

  function orbBadge(sym, small = false) {
    const k = sym === "D" ? "d" : sym === "C" ? "c" : sym === "E" ? "e" : "";
    if (!k) return "";
    return `${currencyIcon(catalog.core[sym])}<span title="${esc(currencyName(catalog.core[sym]))}" class="orb-badge orb-${k}${small ? " orb-sm" : ""}">${sym}</span>`;
  }

  function updateStartTotal() {
    const rates = state.data?.rates_e;
    if (!rates || !rates.divine) return;
    const d = Math.max(0, Number($("start-d").value || 0));
    const c = Math.max(0, Number($("start-c").value || 0));
    const e = Math.max(0, Number($("start-e").value || 0));
    const total = d * rates.divine + c * rates.chaos + e;
    $("start-total-e").textContent = `≈ ${fmtInt(total)} E`;
  }

  async function postJson(url, body) {
    if (state.mode === "static") {
      const snap = await ensureStaticSnapshot(false);
      if (url === "/api/round/start") return state.localStore.startRound(snap, body);
      if (url === "/api/round/wallet") return state.localStore.updateWallet(snap, body);
      if (url === "/api/round/order/place") return state.localStore.placeOrder(snap, body);
      if (url === "/api/round/order/act") return state.localStore.actOrder(snap, body);
      if (url === "/api/round/end") return state.localStore.endRound(snap, body);
      if (url === "/api/round/history/clear") return state.localStore.clearPastRounds(snap);
      throw new Error(`静态模式不支持操作: ${url}`);
    }
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || `请求失败 (${resp.status})`);
    return data;
  }

  function convertRates(r, base, amount) {
    const rates = { D: r?.divine, C: r?.chaos, E: 1 };
    if (!Object.values(rates).every(n => n > 0) || !Number.isFinite(amount) || amount < 0) return "—";
    return Object.keys(rates).filter(key => key !== base).map(key => {
      const value = amount * rates[base] / rates[key];
      return "≈ " + value.toLocaleString("zh-CN", { maximumSignificantDigits: 6 }) + " " + key;
    }).join(" ");
  }

  function updateRates() {
    $("rates-text").textContent = convertRates(state.data?.rates_e, $("rate-base").value, $("rate-amount").valueAsNumber);
  }

  function renderHeader(data) {
    $("league-name").textContent = data.league || "--";
    updateRates();
    renderSync(data);
  }

  function freshness(data) {
    const ts = Number(data?.range?.max_hour_ts);
    const age = Date.now() / 1000 - ts;
    if (!Number.isFinite(age) || ts <= 0 || age < -300) return "invalid";
    return age >= 10800 ? "expired" : age >= 7200 ? "delayed" : "fresh";
  }

  function blocked(data) {
    return ["invalid", "expired"].includes(freshness(data));
  }

  function renderSync(data) {
    const level = freshness(data);
    const bg = data?.background_sync || {};
    const checking = state.initialCheck || bg.is_syncing;
    const failed = state.failed || bg.last_error;
    const label = {fresh:"行情正常", delayed:"行情延迟", expired:"行情已过期", invalid:"无有效行情"}[level];
    const stamp = level === "invalid" ? "" : " · " + fmtHour(data.range.max_hour_ts);
    const color = checking ? "syncing" : failed || blocked(data) ? "error" : level;
    $("sync-dot").className = "status-dot " + color;
    $("sync-text").textContent = checking ? "正在检查行情…" :
      (failed ? "刷新失败 · " : "") + (failed && level === "fresh" ? "上次行情" : label) + stamp +
      (state.lastCheck ? " · 上次检查成功 " + state.lastCheck : "");
  }

  function computeFingerprint(data) {
    const a = data.active_round;
    const s = data.summary || {};
    const ordSig = (data.active_orders || [])
      .map((o) => `${o.id}:${o.status}:${o.leg}:${o.advice_code}:${Math.floor(o.age_minutes || 0)}:${o.live_sell_recv_min ?? ""}`)
      .join(",");
    const recSig = (data.recommendations || [])
      .map((r) => `${r.id}:${r.pay_qty}:${r.recv_qty_min}-${r.recv_qty_max}`)
      .join(",");
    const pastSig = (data.past_rounds || []).map((r) => r.id).join(",");
    return [
      data.range?.max_hour_ts ?? "",
      data.background_sync?.is_syncing ? 1 : 0,
      data.background_sync?.last_error ?? "",
      a ? `${a.id}:${a.avail_d}:${a.avail_c}:${a.avail_e}` : "none",
      s.filled_legs ?? 0,
      s.cancelled_legs ?? 0,
      ordSig,
      recSig,
      data.rec_empty_reason ?? "none",
      (data.closed_orders || []).length,
      pastSig,
    ].join("|");
  }

  function render(data, silent = false) {
    const fp = computeFingerprint(data) + freshness(data);
    state.data = data;
    renderHeader(data);
    if (silent && fp === state.lastFingerprint) {
      return;
    }
    state.lastFingerprint = fp;

    const active = data.active_round;
    const summary = data.summary;
    const startPanel = $("round-start-panel");
    const cockpit = $("round-cockpit");
    const ordersPanel = $("orders-panel");
    const recsPanel = $("recs-panel");
    const closedDetails = $("closed-details");
    const pastDetails = $("past-details");

    if (!active) {
      startPanel.classList.remove("hidden");
      cockpit.classList.add("hidden");
      $("wallet-edit-box").classList.add("hidden");
      ordersPanel.classList.add("hidden");
      recsPanel.classList.add("hidden");
      closedDetails.classList.add("hidden");
      updateStartTotal();
    } else {
      startPanel.classList.add("hidden");
      cockpit.classList.remove("hidden");
      ordersPanel.classList.remove("hidden");
      recsPanel.classList.remove("hidden");

      const aw = summary.avail_wallet;
      $("rb-avail").innerHTML = `
        <span class="wallet-pill">${orbBadge("D", true)}<strong class="tabular">${fmtInt(aw.d)}</strong></span>
        <span class="wallet-pill">${orbBadge("C", true)}<strong class="tabular">${fmtInt(aw.c)}</strong></span>
        <span class="wallet-pill">${orbBadge("E", true)}<strong class="tabular">${fmtInt(aw.e)}</strong></span>
      `;

      const metaParts = [`起始 ${fmtWalletPlain(summary.start_wallet)}`];
      const lk = summary.locked_wallet;
      const lockedItems = [];
      if (lk.d > 0) lockedItems.push(`${fmtInt(lk.d)} D`);
      if (lk.c > 0) lockedItems.push(`${fmtInt(lk.c)} C`);
      if (lk.e > 0) lockedItems.push(`${fmtInt(lk.e)} E`);
      if (summary.holding_value_e_max > 0) {
        lockedItems.push(`待售≈${fmtRange(summary.holding_value_e_min, summary.holding_value_e_max, " E")}`);
      }
      if (lockedItems.length) metaParts.push(`挂单占用 ${lockedItems.join(" · ")}`);
      $("rb-meta").textContent = metaParts.join("  |  ");

      const pnlEl = $("rb-pnl");
      pnlEl.textContent = fmtRange(summary.net_profit_e_min, summary.net_profit_e_max, " E", true);
      pnlEl.className = `pnl-hero tabular ${pnlClass(summary.net_profit_e_min, summary.net_profit_e_max)}`;
      $("rb-stats").textContent =
        `已成交 ${summary.filled_legs} 笔 · 撤单 ${summary.cancelled_legs} 次` +
        (summary.gold_max > 0 ? ` · 累计盘活 ${fmtGoldRange(summary.gold_min, summary.gold_max)}` : "");

      renderOrders(data.active_orders || []);
      renderRecs(data.recommendations || [], data.rec_empty_reason || "none");
      renderClosed(data.closed_orders || [], closedDetails);
    }

    renderPast(data.past_rounds || [], pastDetails);
  }

  function stepTracker(step1State, step2State, s1Text, s2Text) {
    const icon = (st, num) => (st === "done" ? "✓" : st === "err" ? "!" : num);
    return `
      <div class="step-tracker">
        <span class="st-item is-${step1State}"><i class="st-dot">${icon(step1State, 1)}</i>${esc(s1Text)}</span>
        <span class="st-line"></span>
        <span class="st-item is-${step2State}"><i class="st-dot">${icon(step2State, 2)}</i>${esc(s2Text)}</span>
      </div>
    `;
  }

  function renderOrders(orders) {
    const countEl = $("orders-count");
    const host = $("active-orders-list");
    if (!orders.length) {
      countEl.classList.add("hidden");
      host.innerHTML = `
        <div class="empty-guide">
          <span class="empty-guide-icon">↓</span>
          <span>还没有在途挂单 —— 请从下方挑一条方案，<strong>先去游戏交易所挂好第 1 步买单</strong>，再点卡片上的「已在游戏挂出买单」。</span>
        </div>
      `;
      return;
    }

    countEl.textContent = `${orders.length}`;
    countEl.classList.remove("hidden");

    host.innerHTML = orders
      .map((o) => {
        const isAlert = o.advice_code === "cancel_stale" || o.advice_code === "cancel_drifted";
        const isHolding = o.status === "holding";

        if (isHolding) {
          const sellSym = o.live_sell_symbol || o.target_sell_symbol;
          const sellCid = o.live_sell_currency_id || o.target_sell_currency_id;
          return `<article class="trade-card is-holding">
            <div class="tc-head">
              <div class="tc-title-wrap">
                <div class="tc-title">${currencyLabel(o.pay_currency_id, o.pay_name_sc)} × ${fmtInt(o.pay_qty)}</div>
                <div class="tc-tags">
                  <span class="chip chip-gold">待去游戏挂卖单</span>
                  ${o.live_gold_level ? `<span class="chip ${goldChipClass(o.live_gold_level)}">${esc(o.live_gold_level)}</span>` : ""}
                </div>
              </div>
              <button class="chart-btn" type="button" data-open-item="${esc(o.pay_currency_id)}" data-open-base="${esc(sellCid)}">72h 走势</button>
            </div>

            ${stepTracker("done", "now", "买单已到货", "去挂卖单变现")}

            <div class="guide-banner is-gold">
              第 1 步已买到货！请打开游戏交易所，按下面左右栏挂出第 2 步卖单（数量按保守下沿推算）。
            </div>

            <div class="faustus-box is-sell">
              <div class="faustus-label">
                <span>第 2 步：去游戏交易所这样填</span>
                <span>卖单</span>
              </div>
              <div class="faustus-cols">
                <div class="f-col">
                  <span class="f-col-lbl">左 · 我需要 (I Want)</span>
                  <span class="f-col-val">${fmtIntRange(o.live_sell_recv_min, o.live_sell_recv_max)}</span>
                  <span class="f-col-name">${currencyLabel(sellCid, sellSym)}</span>
                </div>
                <span class="f-arrow">⇄</span>
                <div class="f-col">
                  <span class="f-col-lbl">右 · 我拥有 (I Have)</span>
                  <span class="f-col-val">${fmtInt(o.pay_qty)} 个</span>
                  <span class="f-col-name">${currencyLabel(o.pay_currency_id, o.pay_name_sc)}</span>
                </div>
              </div>
              ${unitPrice(o.pay_qty, o.live_sell_recv_min, o.live_sell_recv_max, sellSym, true)}
              <div class="faustus-ratio">建议比价区间：${shortRate(o.live_sell_price_lo, o.live_sell_price_hi, sellSym)} / 个</div>
            </div>

            <div class="tc-foot stack-actions">
              <div class="tc-metrics">
                <div class="tc-pnl-row">
                  <span class="tc-pnl-lbl">预计本笔盈亏</span>
                  <span class="tc-pnl ${pnlClass(o.live_pnl_e_min, o.live_pnl_e_max)}">${fmtRange(o.live_pnl_e_min, o.live_pnl_e_max, " E", true)}</span>
                </div>
                <span class="tc-sub">本腿预估耗金 ${fmtGoldRange(o.live_gold_min, o.live_gold_max)}</span>
              </div>
              <div class="tc-btns full-row">
                <button class="btn btn-gold btn-sm" type="button" data-act="place_sell" data-oid="${o.id}">已在游戏挂出卖单</button>
                <button class="btn btn-teal btn-sm" type="button" data-act="fill" data-oid="${o.id}">已直接卖出成交</button>
              </div>
              <div class="tc-btns" style="justify-content:flex-end">
                <button class="btn btn-ghost-plain btn-xs" type="button" data-act="abandon" data-oid="${o.id}">自留不卖了（移出跟踪）</button>
              </div>
            </div>
          </article>`;
        }

        const leg1 = Number(o.leg) === 1;
        const recvIsCore = isCoreSymbol(o.recv_symbol);
        const itemIdForChart = leg1 ? o.recv_currency_id : o.pay_currency_id;
        const baseIdForChart = leg1 ? o.pay_currency_id : o.recv_currency_id;
        const fillLabel = leg1
          ? (recvIsCore ? "✓ 买单已成交入账" : "✓ 买单已成交，去挂卖单")
          : "✓ 卖单已成交（收回入账）";
        const cancelLabel = leg1
          ? "✕ 已在游戏撤单（退回本金）"
          : "✕ 已取消卖单（重定卖价）";

        return `<article class="trade-card${isAlert ? " is-alert" : ""}">
          <div class="tc-head">
            <div class="tc-title-wrap">
              <div class="tc-title">${currencyLabel(itemIdForChart, leg1 ? o.recv_name_sc : o.pay_name_sc)}</div>
              <div class="tc-tags">
                <span class="chip ${isAlert ? "chip-warn" : "chip-gold"}">${leg1 ? "买单等待中" : "卖单等待中"}</span>
                <span class="chip tabular">已挂 ${fmtNum(o.age_minutes, 0)} 分钟</span>
              </div>
            </div>
            <button class="chart-btn" type="button" data-open-item="${esc(itemIdForChart)}" data-open-base="${esc(baseIdForChart)}">72h 走势</button>
          </div>

          ${leg1
            ? stepTracker(isAlert ? "err" : "now", "todo", isAlert ? "建议撤单关闭" : "等待买单成交", "成交后挂卖")
            : stepTracker("done", isAlert ? "err" : "now", "买单已成交", isAlert ? "建议取消重挂" : "等待卖单成交")}

          ${isAlert ? `<div class="guide-banner is-warn"><strong>${esc(o.advice_label)}：</strong>${esc(o.advice_reason)}</div>` : ""}

          <div class="faustus-box">
            <div class="faustus-label">
              <span>${leg1 ? "当前挂单（买单）" : "当前挂单（卖单）"}</span>
              <span>${leg1 ? "等成交或撤单" : "等收回通货"}</span>
            </div>
            <div class="faustus-cols">
              <div class="f-col">
                <span class="f-col-lbl">左 · 我需要 (I Want)</span>
                <span class="f-col-val">${fmtIntRange(o.recv_qty_min, o.recv_qty_max)}</span>
                <span class="f-col-name">${currencyLabel(o.recv_currency_id, o.recv_name_sc)}</span>
              </div>
              <span class="f-arrow">⇄</span>
              <div class="f-col">
                <span class="f-col-lbl">右 · 我拥有 (I Have)</span>
                <span class="f-col-val">${fmtInt(o.pay_qty)}</span>
                <span class="f-col-name">${currencyLabel(o.pay_currency_id, o.pay_name_sc)}</span>
              </div>
            </div>
            ${unitPrice(o.pay_qty, o.recv_qty_min, o.recv_qty_max, leg1 ? o.pay_symbol : o.recv_symbol, !leg1)}
            ${o.ref_price_lo ? `<div class="faustus-ratio">参考单价：${fmtNum(o.ref_price_lo, 4)} ~ ${fmtNum(o.ref_price_hi, 4)} ${esc(leg1 ? o.pay_symbol : o.recv_symbol)}</div>` : ""}
          </div>

          <div class="tc-foot stack-actions">
            <div class="tc-metrics">
              <div class="tc-pnl-row">
                <span class="tc-pnl-lbl">预估净赚</span>
                <span class="tc-pnl ${pnlClass(o.est_profit_e_min, o.est_profit_e_max)}">${fmtRange(o.est_profit_e_min, o.est_profit_e_max, " E", true)}</span>
              </div>
              <span class="tc-sub">已记预估耗金 ${fmtGoldRange(o.gold_min, o.gold_max)}</span>
            </div>
            <div class="tc-btns full-row">
              <button class="btn btn-teal btn-sm" type="button" data-act="fill" data-oid="${o.id}">${fillLabel}</button>
              <button class="btn ${isAlert ? "btn-danger" : "btn-subtle"} btn-sm" type="button" data-act="cancel" data-oid="${o.id}">${cancelLabel}</button>
            </div>
          </div>
        </article>`;
      })
      .join("");

    host.querySelectorAll("button[data-act]").forEach((btn) => {
      btn.addEventListener("click", () => handleOrderAction(btn, Number(btn.dataset.oid), btn.dataset.act));
    });
    host.querySelectorAll("button[data-open-item]").forEach((btn) => {
      btn.addEventListener("click", () => openPairDrawer(btn.dataset.openItem, btn.dataset.openBase));
    });
  }

  function renderRecs(recs, emptyReason = "none") {
    const countEl = $("recs-count");
    const host = $("recs-list");
    if (blocked(state.data)) {
      recs = [];
      emptyReason = "stale";
    }
    if (!recs.length) {
      countEl.classList.add("hidden");
      let msg = "当前暂无达到门槛的区间机会，继续安心刷图即可，后台有新数据或挂单释放后会自动更新。";
      if (emptyReason === "stale") {
        msg = "行情已过期或不可用，暂停新买单推荐。已有订单仍可管理。";
      } else if (emptyReason === "slots_full") {
        msg = "当前已有 5 笔交易正在跟进，先等上方挂单成交或撤单空出位置后，会自动补充新推荐。";
      } else if (emptyReason === "action_pending") {
        msg = "上方有多笔「已到货待挂卖单」或「建议撤单」待处理，请先同步处理后再看新买单。";
      }
      host.innerHTML = `<div class="empty-guide"><span class="empty-guide-icon">—</span><span>${esc(msg)}</span></div>`;
      return;
    }

    countEl.textContent = `${recs.length} 条`;
    countEl.classList.remove("hidden");

    host.innerHTML = recs
      .map(
        (r, idx) => `<article class="trade-card">
          <div class="tc-head">
            <div class="tc-title-wrap">
              <div class="tc-title">${currencyLabel(r.item_id, r.item_name_sc)}</div>
              <div class="tc-tags">
                <span class="chip">${esc(r.strategy_label)}</span>
                <span class="chip ${goldChipClass(r.gold_level)}">${esc(r.gold_level)}</span>
                ${r.category_sc ? `<span class="chip">${esc(r.category_sc)}</span>` : ""}
              </div>
            </div>
            <button class="chart-btn" type="button" data-open-item="${esc(r.item_id)}" data-open-base="${esc(r.pay_currency_id)}">72h 走势</button>
          </div>

          <div class="faustus-box is-primary">
            <div class="faustus-label">
              <span>第 1 步：现在去游戏交易所这样填</span>
              <span>买单</span>
            </div>
            <div class="faustus-cols">
              <div class="f-col">
                <span class="f-col-lbl">左 · 我需要 (I Want)</span>
                <span class="f-col-val">${fmtIntRange(r.recv_qty_min, r.recv_qty_max)} 个</span>
                <span class="f-col-name">${currencyLabel(r.item_id, r.item_name_sc)}</span>
              </div>
              <span class="f-arrow">⇄</span>
              <div class="f-col">
                <span class="f-col-lbl">右 · 我拥有 (I Have)</span>
                <span class="f-col-val">${fmtInt(r.pay_qty)} ${esc(r.pay_symbol)}</span>
                <span class="f-col-name">${currencyLabel(r.pay_currency_id, r.pay_symbol)}</span>
              </div>
            </div>
            <div class="unit-price">建议买入 ${fmtInt(r.recv_qty_min)} 个 · 单价 ≈ ${fmtNum(r.pay_qty / r.recv_qty_min, 6)} ${esc(r.pay_symbol)} · 合计 ${fmtInt(r.pay_qty)} ${esc(r.pay_symbol)}</div>
            <div class="faustus-ratio">比价落在 ${shortRate(r.buy_price_lo, r.buy_price_hi, r.pay_symbol)} / 个 即可挂出</div>
          </div>

          <div class="next-step-preview">
            <span class="ns-left"><span class="ns-title">第 2 步预告（买到后再卖）：</span>建议卖出 ${fmtInt(r.recv_qty_min)} 个 · 单价 ≈ ${fmtNum(r.sell_recv_min / r.recv_qty_min, 6)} ${esc(r.target_sell_symbol)} · 合计 ${fmtInt(r.sell_recv_min)} ${esc(r.target_sell_symbol)}（按实际到货量调整）</span>
            <span class="ns-right">预计收回 <b>${fmtIntRange(r.sell_recv_min, r.sell_recv_max)} ${currencyLabel(r.target_sell_currency_id, r.target_sell_symbol)}</b></span>
          </div>

          <div class="tc-foot">
            <div class="tc-metrics">
              <div class="tc-pnl-row">
                <span class="tc-pnl-lbl">预估净赚</span>
                <span class="tc-pnl ${pnlClass(r.est_profit_e_min, r.est_profit_e_max)}">${fmtRange(r.est_profit_e_min, r.est_profit_e_max, " E", true)}</span>
              </div>
              <span class="tc-sub">约等 ${fmtInt(r.est_wait_minutes)} 分钟 · 双腿 ${fmtGoldRange(r.gold_min, r.gold_max)}</span>
            </div>
            <div class="tc-btns">
              <button class="btn btn-gold btn-sm" type="button" data-place-idx="${idx}">已在游戏挂出买单</button>
            </div>
          </div>
        </article>`
      )
      .join("");

    host.querySelectorAll("button[data-place-idx]").forEach((btn) => {
      btn.addEventListener("click", () => handlePlace(btn, recs[Number(btn.dataset.placeIdx)]));
    });
    host.querySelectorAll("button[data-open-item]").forEach((btn) => {
      btn.addEventListener("click", () => openPairDrawer(btn.dataset.openItem, btn.dataset.openBase));
    });
  }

  function renderClosed(orders, detailsEl) {
    if (!orders.length) {
      detailsEl.classList.add("hidden");
      return;
    }
    detailsEl.classList.remove("hidden");
    $("closed-count").textContent = `(${orders.length})`;
    $("tbody-closed").innerHTML = orders
      .map((o) => {
        const st = o.status === "filled" ? `<span class="chip chip-ok">已成交</span>` : `<span class="chip">已撤单</span>`;
        const recv = o.recv_qty_min > 0 ? `${fmtIntRange(o.recv_qty_min, o.recv_qty_max)} ${currencyLabel(o.recv_currency_id, o.recv_symbol)}` : currencyLabel(o.recv_currency_id, o.recv_name_sc);
        return `<tr>
          <td class="tabular">${fmtTime(o.closed_at || o.updated_at)}</td>
          <td>${Number(o.leg) === 1 ? "第 1 步买单" : "第 2 步卖单"}</td>
          <td class="tabular">${fmtInt(o.pay_qty)} ${currencyLabel(o.pay_currency_id, o.pay_symbol)} → ${recv}</td>
          <td>${st}</td>
          <td class="tabular">${fmtGoldRange(o.gold_min, o.gold_max)}</td>
        </tr>`;
      })
      .join("");
  }

  function renderPast(rounds, detailsEl) {
    if (!rounds.length) {
      detailsEl.classList.add("hidden");
      return;
    }
    detailsEl.classList.remove("hidden");
    $("past-count").textContent = `(${rounds.length})`;
    $("tbody-past").innerHTML = rounds
      .map((r) => {
        const s = r.end_summary || {};
        const pLo = s.net_profit_e_min ?? 0;
        const pHi = s.net_profit_e_max ?? 0;
        const actual =
          s.actual_net_profit_e !== undefined
            ? `<span class="${s.actual_net_profit_e >= 0 ? "pnl-pos" : "pnl-neg"}">${fmtSigned(s.actual_net_profit_e)} E</span>`
            : `<span style="color:var(--muted)">未填</span>`;
        return `<tr>
          <td class="tabular">#${r.id}</td>
          <td class="tabular">${fmtTime(r.started_at)} → ${fmtTime(r.ended_at)}</td>
          <td class="tabular">${fmtWalletPlain(s.start_wallet)}</td>
          <td class="tabular ${pnlClass(pLo, pHi)}">${fmtRange(pLo, pHi, " E", true)}</td>
          <td class="tabular">${actual}</td>
          <td class="tabular">${s.filled_legs ?? 0} 成 / ${s.cancelled_legs ?? 0} 撤</td>
        </tr>`;
      })
      .join("");
  }

  async function loadCurrent(silent = false, forceSnap = false) {
    if (state.loading) return;
    state.loading = true;
    state.initialCheck = !silent;
    if (state.initialCheck) renderSync(state.data);
    try {
      await readCurrent(silent, forceSnap);
      state.lastCheck = new Date().toTimeString().slice(0, 8);
      state.failed = false;
    } catch (err) {
      state.failed = true;
      if (!silent) toast("加载失败：" + err.message);
    } finally {
      state.initialCheck = state.loading = false;
      renderSync(state.data);
    }
  }

  async function readCurrent(silent, forceSnap) {
    if (state.mode === "detecting") {
      if (isLikelyStaticHost()) {
        state.mode = "static";
      } else {
        try {
          const probe = await fetch("./api/round/current", { cache: "no-store", signal: AbortSignal.timeout(20000) });
          const ctype = probe.headers.get("Content-Type") || "";
          if (probe.ok && ctype.includes("application/json")) {
            const data = await probe.json();
            if (data && data.ok) {
              state.mode = "api";
              render(data, silent);
              return;
            }
          }
        } catch {
          // Fall through to static mode
        }
        state.mode = "static";
      }
    }

    if (state.mode === "static") {
      const snap = await ensureStaticSnapshot(forceSnap);
      const data = state.localStore.getCurrentPayload(snap);
      render(data, silent);
      return;
    }

    const resp = await fetch("./api/round/current", { cache: "no-store", signal: AbortSignal.timeout(20000) });
    const data = await resp.json();
    if (!data.ok) {
      throw new Error(data.error || "加载失败");
    }
    render(data, silent);
  }

  async function handleStart() {
    const btn = $("btn-start-round");
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "正在开启…";
    try {
      const data = await postJson("/api/round/start", {
        d: Number($("start-d").value || 0),
        c: Number($("start-c").value || 0),
        e: Number($("start-e").value || 0),
      });
      render(data);
      toast("本轮规划已开启");
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }

  async function handlePlace(btn, rec) {
    if (!rec || state.busy) return;
    if (blocked(state.data)) return toast("行情已过期，请刷新行情");
    state.busy = true;
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "登记中…";
    try {
      const data = await postJson("/api/round/order/place", {
        strategy: rec.strategy,
        pay_currency_id: rec.pay_currency_id,
        pay_qty: rec.pay_qty,
        recv_currency_id: rec.recv_currency_id,
        recv_qty_min: rec.recv_qty_min,
        recv_qty_max: rec.recv_qty_max,
        target_sell_currency_id: rec.target_sell_currency_id,
        target_sell_price_lo: rec.target_sell_price_lo,
        target_sell_price_hi: rec.target_sell_price_hi,
        est_profit_e_min: rec.est_profit_e_min,
        est_profit_e_max: rec.est_profit_e_max,
        gold_weight: rec.gold_weight,
        est_wait_minutes: rec.est_wait_minutes,
        entry_cost_e: rec.entry_cost_e,
        buy_price_lo: rec.buy_price_lo,
        buy_price_hi: rec.buy_price_hi,
      });
      render(data);
      toast(`已记入跟进：${currencyName(rec.item_id, rec.item_name_sc)}`);
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
      btn.textContent = orig;
    } finally {
      state.busy = false;
    }
  }

  async function handleOrderAction(btn, orderId, action) {
    if (state.busy) return;
    state.busy = true;
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "同步中…";
    try {
      const data = await postJson("/api/round/order/act", { order_id: orderId, action });
      render(data);
      const msgs = {
        fill: "已同步成交状态",
        cancel: "已同步撤单",
        place_sell: "已记入卖单跟进",
        abandon: "已移出跟踪",
      };
      toast(msgs[action] || "已更新");
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
      btn.textContent = orig;
    } finally {
      state.busy = false;
    }
  }

  async function handleSaveWallet() {
    const btn = $("btn-save-wallet");
    btn.disabled = true;
    try {
      const data = await postJson("/api/round/wallet", {
        avail_d: Number($("edit-d").value || 0),
        avail_c: Number($("edit-c").value || 0),
        avail_e: Number($("edit-e").value || 0),
      });
      $("wallet-edit-box").classList.add("hidden");
      render(data);
      toast("可用仓位已更新");
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
    }
  }

  function openEndModal() {
    $("end-actual-d").value = "";
    $("end-actual-c").value = "";
    $("end-actual-e").value = "";
    $("end-backdrop").classList.remove("hidden");
    $("end-modal").classList.remove("hidden");
  }

  function closeEndModal() {
    $("end-backdrop").classList.add("hidden");
    $("end-modal").classList.add("hidden");
  }

  async function handleConfirmEnd() {
    const btn = $("btn-confirm-end");
    btn.disabled = true;
    btn.textContent = "结算中…";
    try {
      const body = {};
      const ad = $("end-actual-d").value;
      const ac = $("end-actual-c").value;
      const ae = $("end-actual-e").value;
      if (ad !== "" || ac !== "" || ae !== "") {
        body.actual_d = ad === "" ? 0 : Number(ad);
        body.actual_c = ac === "" ? 0 : Number(ac);
        body.actual_e = ae === "" ? 0 : Number(ae);
      }
      const data = await postJson("/api/round/end", body);
      closeEndModal();
      render(data);
      $("past-details").open = true;
      const s = data.ended_round?.end_summary;
      toast(s ? `本轮已结算：${fmtRange(s.net_profit_e_min, s.net_profit_e_max, " E", true)}` : "本轮已结束", 3600);
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "确认结束并结算";
    }
  }

  function resetClearButton() {
    state.clearArmed = false;
    clearTimeout(state.clearConfirmTimer);
    const btn = $("btn-clear-past");
    if (btn) {
      btn.textContent = "清空结算记录";
      btn.disabled = false;
    }
  }

  async function handleClearPast(ev) {
    ev.preventDefault();
    ev.stopPropagation();
    const btn = $("btn-clear-past");
    if (!state.clearArmed) {
      state.clearArmed = true;
      btn.textContent = "确认清空？";
      clearTimeout(state.clearConfirmTimer);
      state.clearConfirmTimer = setTimeout(resetClearButton, 3500);
      return;
    }
    clearTimeout(state.clearConfirmTimer);
    btn.disabled = true;
    btn.textContent = "清空中…";
    try {
      const data = await postJson("/api/round/history/clear", {});
      state.clearArmed = false;
      render(data, false);
      toast(`已清空 ${data.cleared_rounds || 0} 条历史结算记录`);
    } catch (err) {
      toast(err.message);
    } finally {
      resetClearButton();
    }
  }

  const catalog = window.POE2Currencies || { items: {}, core: {} };

  function currencyName(id, fallback) {
    const m = catalog.items[id];
    if (!m) return fallback || id || "";
    return [...new Set([m.tc, m.en].filter(Boolean))].join(" · ");
  }

  function currencyIcon(id) {
    const { icon, art } = catalog.items[id] || {};
    const path = icon ? "https://web.poecdn.com" + icon : art ? "https://cdn.poe2db.tw/image/" + art : "";
    return path ? `<img class="currency-icon" alt="" referrerpolicy="no-referrer" src="${esc(path)}">` : "";
  }

  function currencyLabel(id, fallback) {
    return currencyIcon(id) + esc(currencyName(id, fallback));
  }

  function renderPriceSvg(series) {
    const active = series.filter((s) => s.traded && s.p_vwap !== null);
    if (!active.length) return `<p class="subcopy">暂无成交历史。</p>`;
    const W = 500, H = 195, pad = { l: 52, r: 12, t: 14, b: 28 };
    const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;
    const vals = active.map((s) => s.p_vwap);
    const lo = Math.min(...vals) * 0.94, hi = Math.max(...vals) * 1.06;
    const xOf = (i) => pad.l + (series.length > 1 ? (i / (series.length - 1)) * pw : pw / 2);
    const yOf = (v) => pad.t + ph - ((v - lo) / (hi - lo || 1)) * ph;
    const pts = series.map((s, i) => (s.traded && s.p_vwap !== null ? `${xOf(i)},${yOf(s.p_vwap)}` : null)).filter(Boolean).join(" ");
    const grid = [0, 0.5, 1].map((t) => {
      const v = lo + (hi - lo) * t, y = yOf(v);
      return `<line x1="${pad.l}" y1="${y}" x2="${pad.l + pw}" y2="${y}" stroke="#232c3d"/><text x="${pad.l - 7}" y="${y + 4}" fill="#7f8a9f" font-size="10.5" text-anchor="end">${fmtNum(v, 3)}</text>`;
    }).join("");
    const xLbl = [0, Math.floor((series.length - 1) / 2), series.length - 1]
      .filter((v, i, a) => v >= 0 && a.indexOf(v) === i)
      .map((i, idx, arr) => `<text x="${xOf(i)}" y="${H - 7}" fill="#7f8a9f" font-size="10.5" text-anchor="${idx === 0 ? "start" : idx === arr.length - 1 ? "end" : "middle"}">${fmtHour(series[i].hour_ts)}</text>`)
      .join("");
    return `<svg viewBox="0 0 ${W} ${H}">${grid}<polyline fill="none" stroke="#dfb86b" stroke-width="2.2" stroke-linejoin="round" points="${pts}"/>${xLbl}</svg>`;
  }

  function renderVolSvg(series) {
    const W = 500, H = 118, pad = { l: 52, r: 12, t: 10, b: 20 };
    const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;
    const maxV = Math.max(1, ...series.map((s) => s.vol_item));
    const bw = Math.max(2, pw / Math.max(1, series.length) - 2);
    const bars = series.map((s, i) => {
      const h = (s.vol_item / maxV) * ph, x = pad.l + (i / Math.max(1, series.length)) * pw;
      const color = s.high_stock_base > 0 ? "#3dc49f" : "#eb7373";
      return `<rect x="${x}" y="${pad.t + ph - h}" width="${bw}" height="${h}" rx="1.5" fill="${color}" fill-opacity="0.78"><title>${fmtHour(s.hour_ts)} 成交 ${s.vol_item}</title></rect>`;
    }).join("");
    return `<svg viewBox="0 0 ${W} ${H}"><line x1="${pad.l}" y1="${pad.t + ph}" x2="${pad.l + pw}" y2="${pad.t + ph}" stroke="#232c3d"/><text x="${pad.l - 7}" y="${pad.t + 10}" fill="#93a0b5" font-size="10.5" text-anchor="end">${fmtInt(maxV)}</text><text x="${pad.l - 7}" y="${pad.t + ph}" fill="#93a0b5" font-size="10.5" text-anchor="end">0</text>${bars}</svg>`;
  }

  async function openPairDrawer(itemId, baseId) {
    $("drawer-title").textContent = "加载走势…";
    $("drawer-subtitle").textContent = "";
    $("drawer-body").innerHTML = "";
    $("drawer-backdrop").classList.remove("hidden");
    $("detail-drawer").classList.remove("hidden");

    let item = {}, base = {}, series = [];
    if (state.mode === "static") {
      try {
        const [snap, hist] = await Promise.all([ensureStaticSnapshot(false), ensurePairHistory()]);
        const qKey = localBaseKeyFor(snap, baseId || snap.core_ids?.exalted);
        item = snap.items?.[itemId] || { name_sc: itemId, gold_fee: "--" };
        base = snap.items?.[baseId || snap.core_ids?.exalted] || { name_sc: qKey };
        const rows = hist[`${itemId}|${qKey}`] || [];
        series = rows.map(([hour_ts, p_vwap, vol_item, has_bid]) => ({
          hour_ts,
          traded: true,
          p_vwap,
          vol_item,
          high_stock_base: has_bid ? 1 : 0,
        }));
      } catch (err) {
        $("drawer-title").textContent = "走势加载失败";
        $("drawer-subtitle").textContent = err.message;
        return;
      }
    } else {
      const qs = new URLSearchParams({ item_id: itemId, base: baseId || "exalted", hours: "72" });
      const resp = await fetch(`./api/pair?${qs.toString()}`);
      const data = await resp.json();
      item = data.item || {};
      base = data.base || {};
      series = data.series || [];
    }

    $("drawer-title").innerHTML = currencyLabel(itemId, item.name_sc);
    $("drawer-subtitle").textContent = `计价币种：${currencyName(baseId, base.name_sc)} · 单件金税 ${item.gold_fee || "--"} 金`;
    $("drawer-body").innerHTML = `
      <div class="chart-card">
        <div class="label-xs">72 小时成交均价（单位：${esc(currencyName(baseId, base.name_sc))}）</div>
        <div class="svg-wrap">${renderPriceSvg(series)}</div>
      </div>
      <div class="chart-card">
        <div class="label-xs">72 小时成交量（绿=有买盘支撑 · 红=单边缺买盘）</div>
        <div class="svg-wrap">${renderVolSvg(series)}</div>
      </div>
    `;
  }

  function closeDrawer() {
    $("detail-drawer").classList.add("hidden");
    $("drawer-backdrop").classList.add("hidden");
  }

  function bindEvents() {
    $("btn-start-round").addEventListener("click", handleStart);
    $("btn-clear-past").addEventListener("click", handleClearPast);
    ["start-d", "start-c", "start-e"].forEach((id) => $(id).addEventListener("input", updateStartTotal));

    $("btn-edit-wallet").addEventListener("click", () => {
      const a = state.data?.active_round;
      if (!a) return;
      $("edit-d").value = a.avail_d;
      $("edit-c").value = a.avail_c;
      $("edit-e").value = a.avail_e;
      $("wallet-edit-box").classList.remove("hidden");
    });
    $("btn-cancel-wallet").addEventListener("click", () => $("wallet-edit-box").classList.add("hidden"));
    $("btn-save-wallet").addEventListener("click", handleSaveWallet);

    $("btn-open-end").addEventListener("click", openEndModal);
    $("btn-close-end").addEventListener("click", closeEndModal);
    $("btn-cancel-end").addEventListener("click", closeEndModal);
    $("end-backdrop").addEventListener("click", closeEndModal);
    $("btn-confirm-end").addEventListener("click", handleConfirmEnd);

    $("btn-close-drawer").addEventListener("click", closeDrawer);
    $("drawer-backdrop").addEventListener("click", closeDrawer);

    // Automatically resync when returning from the game window.
    window.addEventListener("focus", autoRefresh);
    window.addEventListener("online", autoRefresh);
    document.addEventListener("visibilitychange", autoRefresh);
  }

  function autoRefresh() {
    if (document.hidden) return;
    if (state.data) render(state.data, true);
    if (!state.busy) loadCurrent(true, true);
  }

  async function init() {
    document.addEventListener("error", event => {
      if (event.target.classList?.contains("currency-icon")) event.target.remove();
    }, true);
    document.querySelectorAll(".orb-badge").forEach(badge => {
      const id = catalog.core[badge.textContent.trim()];
      badge.title = currencyName(id);
      badge.insertAdjacentHTML("beforebegin", currencyIcon(id));
    });
    bindEvents();
    $("rate-amount").addEventListener("input", updateRates);
    $("rate-base").addEventListener("change", updateRates);
    await loadCurrent(false);
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = setInterval(autoRefresh, state.mode === "static" ? 30000 : 10000);
  }

  init();
})();
