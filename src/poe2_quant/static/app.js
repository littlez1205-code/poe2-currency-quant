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
    let expected;
    if (state.snapshot) {
      const version = await fetch(`./data/version.json?v=${bucket}`, { cache: "no-store", signal: AbortSignal.timeout(10000) });
      if (version.ok) expected = await version.json();
      if (expected === state.snapshot.generated_at) {
        state.snapshotFetchedAt = nowMs;
        return state.snapshot;
      }
    }
    const resp = await fetch(`./data/market_snapshot.json?v=${bucket}`, { cache: "no-store", signal: AbortSignal.timeout(20000) });
    if (!resp.ok) throw new Error(`静态行情快照加载失败 (${resp.status})`);
    const next = await resp.json();
    const hour = next?.range?.max_hour_ts;
    if (!Number.isSafeInteger(hour) || hour <= 0 || hour > nowMs / 1000 ||
        !Number.isSafeInteger(next.generated_at) || next.generated_at < state.snapshot?.generated_at ||
        hour < state.snapshot?.range?.max_hour_ts || next.generated_at < expected) {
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
    return `<div class="unit-price">${sell ? "卖出" : "买入"}单价 ≈ ${price} ${esc(symbol)}</div>`;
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

  function rateLine(r) {
    if (!(r?.divine > 0 && r?.chaos > 0)) return "1 D ≈ -- C ≈ -- E";
    return `1 D ≈ ${fmtNum(r.divine / r.chaos, 2)} C ≈ ${fmtNum(r.divine, 1)} E`;
  }

  function renderHeader(data) {
    $("league-name").textContent = data.league || "--";
    $("rates-text").textContent = rateLine(data.rates_e);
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
    const stamp = level === "invalid" ? "" : " · " + fmtHour(data.range.max_hour_ts) + "–" + fmtHour(Number(data.range.max_hour_ts) + 3600).slice(-5);
    const color = checking ? "syncing" : failed || blocked(data) ? "error" : level;
    $("sync-dot").className = "status-dot " + color;
    $("sync-text").textContent = checking ? "正在检查行情…" :
      (failed ? "刷新失败 · " : "") + (failed && level === "fresh" ? "上次行情" : label) + stamp;
    const published = state.snapshot?.publication;
    const sources = {
      schedule: "🟢 定时自动更新", backup: "🟢 备用自动更新",
      push: "🔵 代码发布更新", manual: "🟡 人工手动更新",
      workflow_dispatch: "旧版触发记录（来源未区分）",
    };
    const source = published ? "后台生成 " + fmtTime(published.generated_at) +
      " · " + (sources[published.source || published.trigger] || "其他") + "\n" : "";
    $("sync-text").title = source + (state.lastCheck ? "页面检查 " + state.lastCheck : "页面尚未检查成功");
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
      renderWallet(aw);
      const start = summary.start_wallet;
      const total = start.d*data.rates_e.divine + start.c*data.rates_e.chaos + start.e;
      const metaParts = [`总资产约 ${fmtNum((total+summary.net_profit_e_min)/data.rates_e.divine,2)} D`];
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
      renderRecs();
      renderClosed(data.closed_orders || [], closedDetails);
    }

    renderPast(data.past_rounds || [], pastDetails);
  }

  function tradeName(id, fallback, base, status) {
    const item = catalog.items[id];
    return `<div class="asset">
      ${currencyIcon(id)}<div><strong>${esc(item?.tc || fallback || id)}</strong>
      <small>${esc(item?.en || "")}</small>
      <div class="trade-status">${esc(status)} <button type="button" class="trend" data-open-item="${esc(id)}" data-open-base="${esc(base)}">72h 走势</button></div>
      </div></div>`;
  }

  function quote(label, value, note) {
    return `<div class="quote"><small>${label}</small><strong>${value}</strong>${note}</div>`;
  }

  function profit(lo, hi, note, label = "整笔预估净收益") {
    return quote(label, `<span class="${pnlClass(lo, hi)}">${fmtRange(lo, hi, " E", true)}</span>`, `<small>${note}</small>`);
  }

  const chosenMarkets = new Map();

  function saleOptions(row, holding) {
    const market = state.mode === "static" ? state.snapshot : state.data;
    const item = holding ? row.pay_currency_id : row.item_id;
    const qty = holding ? row.pay_qty : row.recv_qty_min;
    const key = state.data.league + ":" + (holding ? "order:" + row.id : "idea:" + row.id);
    const options = window.POE2Engine.sellQuotes(market, item, qty, row.entry_cost_e, holding ? null : row);
    const viable = options.filter(q => q.valid && !q.thin && (holding || q.pnl >= 100));
    const best = viable.sort((a,b) => b.pnl - a.pnl)[0];
    const selected = options.find(q => q.valid && q.id === chosenMarkets.get(key)) ||
      (holding && options.find(q => q.valid && q.id === row.target_sell_currency_id)) ||
      best || options.filter(q => q.valid).sort((a,b) => b.pnl-a.pnl)[0];
    return { options, selected, best, key, qty };
  }

  function marketTable(book) {
    return `<div class="market-table">
      <div class="market-line"><span>卖出</span><span>单价</span><span>整笔收回</span><span>净收益 E</span></div>
      ${book.options.map(q => {
        const active = q === book.selected;
        const hint = !q.valid ? (q.total === 0 ? "不足 1" : "无报价") : q.thin ? "量低" : q === book.best ? "优选" : "";
        return `<button type="button" class="market-line" data-market="${esc(q.id)}"
          aria-pressed="${active}" ${q.valid ? "" : "disabled"}>
          <span><b>${q.symbol}</b> ${hint}</span>
          <span>${q.valid ? fmtNum(q.price, 5) : Number.isFinite(q.price) ? "折合 " + fmtNum(q.price, 5) : "—"}</span>
          <span>${q.valid ? fmtInt(q.total) + " " + q.symbol : "—"}</span>
          <span class="${q.valid ? pnlClass(q.pnl,q.pnl) : ""}">${q.valid ? fmtSigned(q.pnl, 1) : "—"}</span>
        </button>`;
      }).join("")}
    </div>`;
  }

  function bindMarkets(host, rows, holding) {
    host.querySelectorAll("[data-market]").forEach(btn => {
      btn.onclick = () => {
        btn.closest(".idea")?.classList.remove("expanded");
        const row = rows[Number(btn.closest("[data-row]").dataset.row)];
        const book = saleOptions(row, holding);
        chosenMarkets.set(book.key, btn.dataset.market);
        const scroll = window.scrollY;
        if (holding) renderOrders(rows);
        else renderRecs();
        window.scrollTo(0, scroll);
      };
    });
  }

  function execution(btn, order, action) {
    const buy = Number(order.leg) === 1;
    const holding = order.status === "holding";
    const placing = action === "place_sell";
    const modal = $("execution"), paid = $("paid"), received = $("received"), choice = $("sell-choice");
    const book = holding ? saleOptions(order, true) : null;
    const name = currencyName(buy ? order.recv_currency_id : order.pay_currency_id);
    $("execution-title").textContent = placing ? "登记卖单" : buy ? "登记买入成交" : "登记卖出成交";
    $("execution-item").textContent = name;
    $("sell-label").hidden = !holding;
    if (holding) {
      choice.replaceChildren(...book.options.map(q => new Option(q.symbol, q.id)));
      choice.value = book.selected?.id || order.target_sell_currency_id || book.options[0].id;
    }
    paid.value = paid.max = order.pay_qty;
    paid.readOnly = placing;
    $("pay-label").textContent = buy ? "实际支付 " + order.pay_symbol : placing ? "挂卖数量" : "实际卖出数量";
    function update() {
      const left = order.pay_qty - paid.valueAsNumber;
      const summary = $("execution-summary");
      if (!paid.validity.valid || !received.validity.valid) {
        summary.textContent = "请填写游戏内的正整数数量。";
        return;
      }
      const price = buy ? paid.valueAsNumber / received.valueAsNumber : received.valueAsNumber / paid.valueAsNumber;
      const symbol = buy ? order.pay_symbol : holding ? choice.selectedOptions[0].text : order.recv_symbol;
      summary.textContent = "单价 ≈ " + fmtNum(price, 6) + " " + symbol + " / 个。" +
        (!left ? "" : (buy ? " 退回 " + fmtInt(left) + " " + symbol : " 剩余 " + fmtInt(left) + " 个转回待售。") +
          (holding ? "" : " 请确认剩余挂单已结束。"));
    }
    function suggest() {
      const q = book?.options.find(x => x.id === choice.value);
      $("receive-label").textContent = buy ? "实际买入数量" : (placing ? "挂单收取 " : "实际收到 ") + (q?.symbol || order.recv_symbol);
      delete received.dataset.edited;
      received.value = q ? (q.valid && !blocked(state.data) && paid.valueAsNumber === order.pay_qty ? q.total : "") : order.recv_qty_min;
      update();
    }
    paid.oninput = () => {
      if (!placing && !received.dataset.edited) received.value = "";
      update();
    };
    choice.onchange = suggest;
    received.oninput = () => { received.dataset.edited = "true"; update(); };
    suggest();
    $("dismiss-execution").onclick = () => modal.close();
    $("execution-form").onsubmit = e => {
      e.preventDefault();
      modal.close();
      handleOrderAction(btn, order.id, action, {
        actual_pay: paid.valueAsNumber, actual_recv: received.valueAsNumber,
        expected_qty: order.pay_qty, expected_status: order.status,
        sell_currency_id: holding ? choice.value : order.recv_currency_id,
      });
    };
    modal.showModal();
  }

  function renderOrders(orders) {
    $("orders-panel").classList.toggle("hidden", !orders.length);
    $("orders-count").textContent = orders.length + "/" + window.POE2Engine.MAX_ACTIVE_ORDERS;
    const host = $("active-orders-list");
    host.innerHTML = orders.map((o, index) => {
      const alert = ["cancel_stale", "cancel_drifted"].includes(o.advice_code);
      const holding = o.status === "holding";
      const buy = Number(o.leg) === 1;
      const id = buy ? o.recv_currency_id : o.pay_currency_id;
      const base = buy ? o.pay_currency_id : o.recv_currency_id;
      const sym = buy ? o.pay_symbol : o.recv_symbol;
      const min = o.recv_qty_min;
      const max = o.recv_qty_max;
      const status = holding ? "待挂卖单" : (buy ? "买单" : "卖单") + " · 已挂 " + fmtNum(o.age_minutes, 0) + " 分钟";
      const action = (act, text, style) => `<button class="btn btn-sm ${style}" type="button" data-act="${act}" data-oid="${o.id}">${text}</button>`;
      if (holding) {
        const book = saleOptions(o, true);
        const q = book.selected;
        return `<article class="deal trading holding" data-row="${index}">
          ${tradeName(id, o.pay_name_sc, q?.id || base, "待售 · " + fmtInt(o.pay_qty) + " 个")}
          ${quote("持仓成本", fmtNum(o.entry_cost_e, 1) + " E", `<small>每个 ${fmtNum(o.entry_cost_e / o.pay_qty, 3)} E</small>`)}
          ${blocked(state.data) ? '<div class="stale-note">行情过期，请按游戏实际数量登记。</div>' : marketTable(book)}
          <div class="deal-actions">
            <small>${q && !blocked(state.data) ? "预计收回 " + fmtInt(q.total) + " " + q.symbol : "手动核对卖价"}</small>
            ${action("place_sell", "登记卖单", "btn-gold")}
            ${action("fill", "已直接卖出", "btn-subtle")}
            ${action("abandon", "自留，移出跟踪", "btn-ghost-plain")}
          </div></article>`;
      }
      return `<article class="deal ${alert ? "alert" : ""}">
        ${tradeName(id, buy ? o.recv_name_sc : o.pay_name_sc, base, status)}
        <div class="pair">
          ${quote(buy ? "买入数量" : "预计收回", fmtIntRange(min, max) + (buy ? " 个" : " " + esc(sym)), "")}
          ${quote(buy ? "支付总额" : "卖出数量", fmtInt(o.pay_qty) + (buy ? " " + esc(sym) : " 个"), "")}
          ${unitPrice(o.pay_qty, min, max, sym, !buy)}
        </div>
        ${profit(o.est_profit_e_min, o.est_profit_e_max, "耗金 " + fmtGoldRange(o.gold_min, o.gold_max))}
        <div class="deal-actions">${action("fill", buy ? "买单已成交" : "卖单已成交", "btn-teal") + action("cancel", buy ? "已撤单，退回本金" : "已撤单，保留持仓", alert ? "btn-danger" : "btn-subtle")}
        </div>
        ${alert ? `<div class="warning">${esc(o.advice_label)} · ${esc(o.advice_reason)}</div>` : ""}
      </article>`;
    }).join("");

    bindMarkets(host, orders, true);
    host.querySelectorAll("button[data-act]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const order = orders.find(o => o.id === Number(btn.dataset.oid));
        const act = btn.dataset.act;
        if (act === "fill" || act === "place_sell") execution(btn, order, act);
        else if (act !== "abandon" || confirm("移出后将不再计入持仓，确认自留？")) handleOrderAction(btn, order.id, act);
      });
    });
    host.querySelectorAll("button[data-open-item]").forEach((btn) => {
      btn.addEventListener("click", () => openPairDrawer(btn.dataset.openItem, btn.dataset.openBase));
    });
  }

  const wallets = { D:"divine", C:"chaos", E:"exalted" };
  const sizes = new Map();
  let payment, pageSize = 10, sortIndex = 5, direction = -1, roundKey;

  function renderWallet(aw) {
    const data = state.data;
    const key = "poe2_payment:" + data.league;
    const current = key + ":" + data.active_round.id;
    if (current !== roundKey) {
      roundKey = current;
      sizes.clear();
      chosenMarkets.clear();
      pageSize = 10;
      try { payment = localStorage.getItem(key); } catch { payment = null; }
    }
    const symbols = Object.keys(wallets);
    const value = sym => aw[sym.toLowerCase()] * data.rates_e[wallets[sym]];
    if (!symbols.includes(payment)) {
      payment = symbols.reduce((a,b) => value(a) >= value(b) ? a : b);
    }
    try { localStorage.setItem(key, payment); } catch { /* ephemeral selection */ }
    const host = $("rb-avail");
    host.innerHTML = symbols.map(sym => `<button type="button" class="wallet-pill"
      data-pay="${sym}" aria-pressed="${payment === sym}" title="${esc(currencyName(catalog.core[sym],sym))}">
      ${orbBadge(sym,true)}<strong class="tabular">${fmtInt(aw[sym.toLowerCase()])}</strong></button>`).join("");
    host.querySelectorAll("[data-pay]").forEach(b => b.onclick = () => {
      payment = b.dataset.pay;
      pageSize = 10;
      renderWallet(aw);
      renderRecs();
    });
  }

  function resizeLot(row, qty) {
    const pay = Math.ceil(qty * row.buy_price_hi);
    return {...row, pay_qty:pay, recv_qty_min:qty, recv_qty_max:qty,
      entry_cost_e:pay * state.data.rates_e[row.pay_currency_key]};
  }

  function lotDetails(r, q) {
    const market = state.mode === "static" ? state.snapshot : state.data;
    const qty = r.recv_qty_min;
    const key = wallets[q.symbol];
    const buy = market.bands_12[r.item_id + "|" + r.pay_currency_key];
    const sell = market.bands_12[r.item_id + "|" + key];
    const volume = Math.min(buy.hourly_rate_x, sell.hourly_rate_x);
    const wait = Math.max(12, Math.ceil(90 * qty / Math.max(.2, .12 * volume)));
    const upper = Math.max(q.total, Math.floor(qty * (sell.sell_hi || sell.sell_lo)));
    const outRate = market.rates_e[key];
    const gold = window.POE2Engine.computeGoldMetrics;
    const g1 = gold(market,r.item_id,qty,qty,r.entry_cost_e,r.entry_cost_e/qty);
    const g2 = gold(market,q.id,q.total,upper,upper*outRate,outRate);
    return {wait, high: upper*outRate-r.entry_cost_e, gold:fmtGoldRange(g1.gold_min+g2.gold_min,g1.gold_max+g2.gold_max)};
  }

  function renderRecs(focusId) {
    const data = state.data;
    const host = $("recs-list");
    const count = $("recs-count");
    const rate = data.rates_e[wallets[payment]];
    const full = data.active_orders.length >= window.POE2Engine.MAX_ACTIVE_ORDERS;
    $("rec-title").textContent = payment + " 买入机会";
    const labels = ["通货", "单个利润", "推荐数量", "买入单价", "卖出单价", "总利润", "操作"];
    const cell = (i, value) => `<div class="metric"><small>${labels[i]}</small>${value}</div>`;
    const opened = new Set([...host.querySelectorAll(".idea.expanded")].map(el => el.dataset.idea));
    const rows = [];
    for (const original of blocked(data) ? [] : data.recommendations) {
      if (original.pay_symbol !== payment) continue;
      const custom = sizes.get(original.id);
      const qty = custom && custom <= original.max_qty ? custom : original.recv_qty_min;
      const r = resizeLot(original, qty);
      const book = saleOptions(r, false);
      const q = book.selected;
      if (!q || (!custom && !book.best)) continue;
      const fields = [catalog.items[r.item_id]?.tc || r.item_name_sc, q.pnl/qty, qty,
        r.pay_qty/qty, q.price*data.rates_e[wallets[q.symbol]], q.pnl];
      rows.push({r,original,book,q,fields});
    }
    rows.sort((a,b) => direction * (sortIndex === 0 ?
      a.fields[0].localeCompare(b.fields[0],"zh") : a.fields[sortIndex]-b.fields[sortIndex]));
    count.textContent = rows.length;
    count.classList.toggle("hidden", !rows.length);
    if (!rows.length) {
      const msg = blocked(data) ? "行情已过期或不可用，暂停新买单推荐。已有订单仍可管理。" :
        !data.summary.avail_wallet[payment.toLowerCase()] ? payment+" 可用余额为零，请切换支付通货。" :
        "当前余额和行情下暂无符合条件的交易。";
      host.innerHTML = `<div class="empty-guide">${msg}</div>`;
      return;
    }

    const focusIndex = rows.findIndex(x => x.r.id === focusId);
    if (focusIndex >= pageSize) pageSize = Math.ceil((focusIndex + 1) / 10) * 10;
    const visible = rows.slice(0,pageSize);
    const gain = n => `<span class="${pnlClass(n,n)}">${n>0?"+":""}${(n/rate).toLocaleString("zh-CN",{maximumSignificantDigits:5})} ${payment}</span>`;
    const price = (n,sym) => n.toLocaleString("zh-CN",{maximumSignificantDigits:6})+" "+esc(sym);
    host.innerHTML = '<div class="idea heading">' + labels.map((label,i) => i===6 ? "<span>操作</span>" :
      `<button class="sort-col" data-sort="${i}">${label}${sortIndex===i ? direction===1?" ↑":" ↓":""}</button>`).join("") + "</div>" +
      visible.map(({r,original,q,book},idx) => {
        const qty = r.recv_qty_min;
        const open = opened.has(String(r.id));
        const detail = lotDetails(r,q);
        const reason = full ? "在途已满" : q.thin ? "量低" : q.pnl<100 ? "低于 100 E" : "";
        return `<article class="idea${open?" expanded":""}" data-row="${idx}" data-idea="${esc(r.id)}">
          ${tradeName(r.item_id,r.item_name_sc,r.pay_currency_id,"")}
          ${cell(1,gain(q.pnl/qty))}
          ${cell(2,`<button class="compare" aria-expanded="${open}" aria-label="调整数量 ${qty}">${fmtInt(qty)} 个</button>`)}
          ${cell(3,price(r.pay_qty/qty,r.pay_symbol))}
          ${cell(4,`<button class="compare" aria-expanded="${open}" title="比较 D / C / E 卖价">${price(q.price,q.symbol)} <span class="compare-arrow" aria-hidden="true">⌄</span></button>`)}
          ${cell(5,`<button class="compare" aria-expanded="${open}" title="查看利润区间">${gain(q.pnl)}</button>`)}
          <button class="btn btn-gold btn-sm" data-place-idx="${idx}" ${reason?"disabled":""}>${reason||"已挂买单"}</button>
          <div class="breakdown">
            <div>
              <form class="lot-form"><label>买入 <input type="number" value="${qty}" min="1" max="${original.max_qty}" required aria-label="买入数量"></label>
                <button class="link-action">应用</button><button type="button" class="link-action reset-size">恢复推荐</button></form>
              <p>最多 ${fmtInt(original.max_qty)} 个 · 共付 ${fmtInt(r.pay_qty)} ${payment}</p>
              <p>卖出 ${fmtInt(qty)} 个，预计收回 ${fmtInt(q.total)} ${q.symbol}</p>
              <small>预计 ${detail.wait} 分钟 · 耗金 ${detail.gold}</small>
              <small>利润区间 ${gain(q.pnl)} ～ ${gain(detail.high)}</small>
            </div>${marketTable(book)}
          </div></article>`;
      }).join("") + (rows.length>pageSize ? '<button class="more-ideas link-action">查看更多 ↓</button>' : "");
    host.querySelectorAll("[data-sort]").forEach(btn => btn.onclick = () => {
      const i = Number(btn.dataset.sort);
      direction = i===sortIndex ? -direction : i===0 ? 1 : -1;
      sortIndex = i;
      renderRecs();
    });
    const more = host.querySelector(".more-ideas");
    if (more) more.onclick = () => { pageSize += 10; renderRecs(); };
    host.querySelectorAll("[data-row]").forEach(el => {
      const {r,q} = visible[Number(el.dataset.row)];
      const form = el.querySelector("form");
      form.onsubmit = e => {
        e.preventDefault();
        const qty = form.querySelector("input").valueAsNumber;
        if (!saleOptions(resizeLot(r,qty),false).selected) return toast("数量不足，无法换回整枚通货");
        sizes.set(r.id,qty);
        renderRecs(r.id);
      };
      form.querySelector(".reset-size").onclick = () => { sizes.delete(r.id); renderRecs(r.id); };
      const toggles = el.querySelectorAll(".compare");
      toggles.forEach(btn => btn.onclick = () => {
        const open = el.classList.toggle("expanded");
        toggles.forEach(b => b.setAttribute("aria-expanded", open));
      });
      const chart = el.querySelector("[data-open-item]");
      chart.onclick = () => openPairDrawer(r.item_id,r.pay_currency_id);
      const place = el.querySelector("[data-place-idx]");
      place.onclick = () => {
        if (full || q.thin || q.pnl < 100) return;
        handlePlace(place,{...r, est_wait_minutes:lotDetails(r,q).wait, target_sell_currency_id:q.id,
          target_sell_price_lo:q.price,target_sell_price_hi:q.price,est_profit_e_min:q.pnl,est_profit_e_max:q.pnl});
      };
    });
    bindMarkets(host,visible.map(x=>x.r),false);
    if (focusIndex >= 0) host.querySelector(`[data-row="${focusIndex}"]`).scrollIntoView({block:"nearest"});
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
    if (blocked(state.data)) return toast("行情已过期，等待自动更新");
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
      $("orders-panel").scrollIntoView({ block: "nearest" });
      toast(`买单已登记，等待成交 · ${currencyName(rec.item_id, rec.item_name_sc)}`);
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
      btn.textContent = orig;
    } finally {
      state.busy = false;
    }
  }

  async function handleOrderAction(btn, orderId, action, fields = {}) {
    if (state.busy) return;
    state.busy = true;
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "同步中…";
    try {
      const data = await postJson("/api/round/order/act", { order_id: orderId, action, ...fields });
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
    const primary = art && "https://cdn.poe2db.tw/image/" + art;
    const official = icon && "https://web.poecdn.com" + icon;
    if (!primary && !official) return "";
    const backup = primary && official ? ` data-fallback="${esc(official)}"` : "";
    return `<img class="currency-icon" alt="" referrerpolicy="no-referrer"${backup} src="${esc(primary || official)}">`;
  }

  function retryCurrencyIcon(event) {
    const img = event.target;
    if (!img.classList?.contains("currency-icon")) return;
    // Retry transient CDN failures once, including items without a GGG URL.
    if (!img.dataset.retried) {
      img.dataset.retried = "1";
      setTimeout(() => {
        if (img.isConnected && !img.naturalWidth) img.src = img.src;
      }, 1200);
      return;
    }
    const fallback = img.dataset.fallback;
    if (fallback) {
      delete img.dataset.fallback;
      img.src = fallback;
    } else {
      img.remove();
    }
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
    document.addEventListener("error", retryCurrencyIcon, true);
    document.querySelectorAll(".orb-badge").forEach(badge => {
      const id = catalog.core[badge.textContent.trim()];
      badge.title = currencyName(id);
      badge.insertAdjacentHTML("beforebegin", currencyIcon(id));
    });
    bindEvents();
    await loadCurrent(false);
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = setInterval(autoRefresh, state.mode === "static" ? 30000 : 10000);
  }

  init();
})();
