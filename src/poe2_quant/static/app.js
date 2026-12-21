(() => {
  const state = {
    status: null,
    recs: null,
    profiles: {},
    backtestLoaded: false,
    weightsDirty: false,
  };

  const $ = (id) => document.getElementById(id);

  function fmtNum(v, digits = 2) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    return Number(v).toLocaleString("zh-CN", {
      minimumFractionDigits: 0,
      maximumFractionDigits: digits,
    });
  }

  function fmtInt(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    return Math.round(Number(v)).toLocaleString("zh-CN");
  }

  function fmtHour(ts) {
    if (!ts) return "--";
    const d = new Date(ts * 1000);
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    const hh = String(d.getHours()).padStart(2, "0");
    return `${mm}-${dd} ${hh}:00`;
  }

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg, ms = 3000) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add("hidden"), ms);
  }

  function safetyColor(score) {
    if (score >= 75) return "#34c2a3";
    if (score >= 55) return "#e0a94d";
    return "#e26d6d";
  }

  function syncWeightLabels() {
    const vals = {
      gold: Number($("w-gold").value),
      speed: Number($("w-speed").value),
      safety: Number($("w-safety").value),
      ease: Number($("w-ease").value),
    };
    const sum = vals.gold + vals.speed + vals.safety + vals.ease || 1;
    $("lbl-w-gold").textContent = `${Math.round((vals.gold / sum) * 100)}%`;
    $("lbl-w-speed").textContent = `${Math.round((vals.speed / sum) * 100)}%`;
    $("lbl-w-safety").textContent = `${Math.round((vals.safety / sum) * 100)}%`;
    $("lbl-w-ease").textContent = `${Math.round((vals.ease / sum) * 100)}%`;
    $("lbl-spread").textContent = `${$("ctrl-spread").value}%`;
  }

  function applyProfileWeights(profileKey) {
    const prof = state.profiles[profileKey];
    if (!prof) return;
    $("w-gold").value = Math.round(prof.weights.gold * 100);
    $("w-speed").value = Math.round(prof.weights.speed * 100);
    $("w-safety").value = Math.round(prof.weights.safety * 100);
    $("w-ease").value = Math.round(prof.weights.ease * 100);
    state.weightsDirty = false;
    syncWeightLabels();
  }

  function buildParams() {
    const p = new URLSearchParams({
      league: $("ctrl-league").value,
      base: $("ctrl-base").value,
      gold: $("ctrl-gold").value,
      capital: $("ctrl-capital").value,
      window: $("ctrl-window").value,
      profile: $("ctrl-profile").value,
      spread_capture: String(Number($("ctrl-spread").value) / 100),
    });
    const cat = $("ctrl-category").value;
    if (cat) p.set("category", cat);
    if (state.weightsDirty) {
      p.set("w_gold", $("w-gold").value);
      p.set("w_speed", $("w-speed").value);
      p.set("w_safety", $("w-safety").value);
      p.set("w_ease", $("w-ease").value);
    }
    return p;
  }

  async function loadStatus() {
    const resp = await fetch("/api/status");
    const data = await resp.json();
    state.status = data;
    state.profiles = {};
    for (const p of data.profiles || []) state.profiles[p.key] = p;

    const leagueSel = $("ctrl-league");
    const prevLeague = leagueSel.value;
    leagueSel.innerHTML = (data.leagues || [])
      .map((l) => `<option value="${esc(l.league)}">${esc(l.league)} (${l.pair_count} 对)</option>`)
      .join("");
    if (prevLeague && [...leagueSel.options].some((o) => o.value === prevLeague)) {
      leagueSel.value = prevLeague;
    } else if (data.default_league) {
      leagueSel.value = data.default_league;
    }

    const baseSel = $("ctrl-base");
    const prevBase = baseSel.value || "exalted";
    baseSel.innerHTML = (data.base_currencies || [])
      .map((b) => `<option value="${esc(b.key)}">${esc(b.name_sc)} (${b.gold_fee} 金)</option>`)
      .join("");
    baseSel.value = prevBase;

    const catSel = $("ctrl-category");
    const prevCat = catSel.value;
    catSel.innerHTML =
      `<option value="">全部通货品类</option>` +
      (data.categories || [])
        .map((c) => `<option value="${esc(c.id)}">${esc(c.name_sc)} / ${esc(c.name_en)}</option>`)
        .join("");
    catSel.value = prevCat;

    const rng = data.range || {};
    $("status-badge").textContent = rng.hours_count
      ? `补丁 ${data.patch} · ${rng.hours_count}h · 至 ${fmtHour(rng.max_hour_ts)}`
      : `补丁 ${data.patch} · 暂无数据`;
    $("kpi-hours").textContent = rng.hours_count ? `${rng.hours_count} 小时` : "0 小时";
    $("kpi-patch").textContent = `客户端解包 ${data.patch} · ${data.exchange_items_count} 种商品`;
    applyProfileWeights($("ctrl-profile").value);
  }

  function renderParetoChart(rows) {
    const host = $("pareto-chart");
    if (!rows || !rows.length) {
      host.innerHTML = `<p class="pane-note">当前筛选条件下没有满足整数挂单与预算约束的标的。</p>`;
      return;
    }
    const W = 1120;
    const H = 315;
    const pad = { l: 78, r: 44, t: 22, b: 46 };
    const pw = W - pad.l - pad.r;
    const ph = H - pad.t - pad.b;

    const times = rows.map((r) => Math.max(2, r.est_fill_minutes));
    const minT = Math.min(...times);
    const maxT = Math.max(...times);
    const logLo = Math.log10(Math.max(1, minT * 0.85));
    const logHi = Math.log10(Math.max(minT * 1.5, maxT * 1.15));

    const effs = rows.map((r) => r.adj_gold_eff);
    const maxE = Math.max(1, ...effs) * 1.12;
    const maxSlot = Math.max(1, ...rows.map((r) => r.hourly_slot_profit));

    const xOf = (t) => pad.l + ((Math.log10(Math.max(1, t)) - logLo) / (logHi - logLo || 1)) * pw;
    const yOf = (e) => pad.t + ph - (Math.max(0, e) / maxE) * ph;

    const ticksX = [5, 10, 20, 30, 60, 120, 240, 480].filter((t) => Math.log10(t) >= logLo && Math.log10(t) <= logHi);
    const gridX = ticksX
      .map((t) => {
        const x = xOf(t);
        return `<line x1="${x}" y1="${pad.t}" x2="${x}" y2="${pad.t + ph}" stroke="#232c3d" stroke-dasharray="3,4"/>
                <text x="${x}" y="${H - 18}" fill="#93a1b8" font-size="11" text-anchor="middle">${t}m</text>`;
      })
      .join("");

    const ticksY = 5;
    const gridY = Array.from({ length: ticksY + 1 }, (_, i) => {
      const val = (maxE / ticksY) * i;
      const y = yOf(val);
      return `<line x1="${pad.l}" y1="${y}" x2="${pad.l + pw}" y2="${y}" stroke="#232c3d" stroke-dasharray="3,4"/>
              <text x="${pad.l - 8}" y="${y + 4}" fill="#93a1b8" font-size="11" text-anchor="end">${fmtNum(val, 1)}</text>`;
    }).join("");

    const paretoPts = rows
      .filter((r) => r.is_pareto)
      .sort((a, b) => a.est_fill_minutes - b.est_fill_minutes);
    const paretoLine =
      paretoPts.length >= 2
        ? `<polyline fill="none" stroke="#d9b066" stroke-width="1.8" stroke-dasharray="5,4" opacity="0.8" points="${paretoPts
            .map((p) => `${xOf(p.est_fill_minutes)},${yOf(p.adj_gold_eff)}`)
            .join(" ")}" />`
        : "";

    // Place labels with simple vertical collision avoidance and right-edge flipping.
    const placedLabels = [];
    const labelMap = new Map();
    const toLabel = rows
      .filter((r) => r.is_pareto || r.rank <= 6)
      .slice(0, 14)
      .sort((a, b) => a.rank - b.rank);
    for (const r of toLabel) {
      const cx = xOf(r.est_fill_minutes);
      const cy = yOf(r.adj_gold_eff);
      const rad = 5 + 9 * Math.sqrt(Math.max(0, r.hourly_slot_profit) / maxSlot);
      const alignEnd = cx > W - 150;
      const lx = alignEnd ? cx - rad - 5 : cx + rad + 5;
      let ly = cy + 4;
      const approxW = Math.max(48, r.name_sc.length * 11);
      const lxMin = alignEnd ? lx - approxW : lx;
      const lxMax = alignEnd ? lx : lx + approxW;
      let ok = false;
      for (const dy of [0, -13, 13, -26, 26]) {
        const candY = ly + dy;
        if (candY < pad.t + 10 || candY > pad.t + ph - 4) continue;
        const collides = placedLabels.some(
          (p) => Math.abs(p.y - candY) < 12 && !(lxMax < p.xMin || lxMin > p.xMax)
        );
        if (!collides) {
          ly = candY;
          ok = true;
          break;
        }
      }
      if (ok) {
        placedLabels.push({ xMin: lxMin, xMax: lxMax, y: ly });
        labelMap.set(r.item_id, {
          x: lx,
          y: ly,
          anchor: alignEnd ? "end" : "start",
          fill: r.is_pareto ? "#e8c882" : "#cbd5e1",
        });
      }
    }

    const bubbles = rows
      .slice()
      .reverse()
      .map((r) => {
        const cx = xOf(r.est_fill_minutes);
        const cy = yOf(r.adj_gold_eff);
        const rad = 5 + 9 * Math.sqrt(Math.max(0, r.hourly_slot_profit) / maxSlot);
        const fill = safetyColor(r.score_safety);
        const stroke = r.is_pareto ? "#d9b066" : "rgba(255,255,255,0.22)";
        const sw = r.is_pareto ? 2.4 : 1;
        const tip = `${r.name_sc} (${r.name_en})\n总分 ${r.score_total} | 安全 ${r.score_safety}\n风调每万金 ${r.adj_gold_eff} | 预计耗时 ${r.est_fill_minutes}m\n整数方案: ${r.lot.base_in}→${r.lot.qty_item}→${r.lot.base_out}`;
        const lm = labelMap.get(r.item_id);
        const label = lm
          ? `<text x="${lm.x.toFixed(1)}" y="${lm.y.toFixed(1)}" text-anchor="${lm.anchor}" fill="${lm.fill}" font-size="11">${esc(r.name_sc)}</text>`
          : "";
        return `<g class="bubble" data-item-id="${esc(r.item_id)}">
                  <title>${esc(tip)}</title>
                  <circle cx="${cx}" cy="${cy}" r="${rad.toFixed(1)}" fill="${fill}" fill-opacity="0.72" stroke="${stroke}" stroke-width="${sw}" />
                  ${label}
                </g>`;
      })
      .join("");

    host.innerHTML = `<svg viewBox="0 0 ${W} ${H}">
      ${gridX}${gridY}
      <line x1="${pad.l}" y1="${pad.t}" x2="${pad.l}" y2="${pad.t + ph}" stroke="#39465e"/>
      <line x1="${pad.l}" y1="${pad.t + ph}" x2="${pad.l + pw}" y2="${pad.t + ph}" stroke="#39465e"/>
      ${paretoLine}
      ${bubbles}
      <text x="${pad.l + pw / 2}" y="${H - 2}" fill="#93a1b8" font-size="11.5" text-anchor="middle">预计单轮周转耗时（分钟，对数轴，越靠左越快）</text>
      <text x="15" y="${pad.t + ph / 2}" fill="#93a1b8" font-size="11.5" text-anchor="middle" transform="rotate(-90 15 ${pad.t + ph / 2})">风险调整每万金净收益</text>
    </svg>`;

    host.querySelectorAll(".bubble").forEach((el) => {
      el.addEventListener("click", () => {
        const id = el.getAttribute("data-item-id");
        const row = rows.find((x) => x.item_id === id);
        if (row) openDetailDrawer(row);
      });
    });
  }

  function filteredSpreadRows() {
    const q = ($("ctrl-search").value || "").trim().toLowerCase();
    const rows = state.recs?.spread_pathways || [];
    if (!q) return rows;
    return rows.filter(
      (r) =>
        r.name_sc.toLowerCase().includes(q) ||
        r.name_tc.toLowerCase().includes(q) ||
        r.name_en.toLowerCase().includes(q) ||
        r.category_sc.toLowerCase().includes(q)
    );
  }

  function renderSpreadTable(rows) {
    const tbody = $("tbody-spread");
    const baseName = state.recs?.meta?.base_name_sc || "本位";
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;color:var(--muted);padding:24px;">无匹配标的，可尝试增大预算或放宽筛选。</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((r) => {
        const lot = r.lot;
        const pTag = r.is_pareto ? `<span class="tag tag-pareto">帕累托</span>` : "";
        const tags =
          pTag +
          r.tags_pos.map((t) => `<span class="tag tag-pos">${esc(t)}</span>`).join("") +
          r.tags_warn.map((t) => `<span class="tag tag-warn">${esc(t)}</span>`).join("");
        return `<tr class="${r.is_pareto ? "pareto-row" : ""}" data-item-id="${esc(r.item_id)}">
          <td class="mono">${r.rank}</td>
          <td>
            <div class="score-cell">
              <span class="score-num" style="color:${safetyColor(r.score_total)}">${r.score_total.toFixed(1)}</span>
              <div class="mini-bars" title="金效 ${r.score_gold} / 速度 ${r.score_speed} / 安全 ${r.score_safety} / 省心 ${r.score_ease}">
                <div class="mini-bar"><i style="width:${r.score_gold}%;background:#d9b066"></i></div>
                <div class="mini-bar"><i style="width:${r.score_speed}%;background:#58a6ff"></i></div>
                <div class="mini-bar"><i style="width:${r.score_safety}%;background:#34c2a3"></i></div>
                <div class="mini-bar"><i style="width:${r.score_ease}%;background:#c084fc"></i></div>
              </div>
            </div>
          </td>
          <td>
            <strong>${esc(r.name_sc)}</strong>
            <span class="subline">${esc(r.name_en)} · ${esc(r.category_sc)} · ${r.gold_fee} 金/个</span>
          </td>
          <td class="mono">
            买：<b>${lot.base_in}</b> ${esc(baseName)} → <b>${lot.qty_item}</b> 个
            <span class="subline">卖：<b>${lot.qty_item}</b> 个 → <b>${lot.base_out}</b> ${esc(baseName)}（ROI ${r.roi_pct}%）</span>
          </td>
          <td class="mono">
            ${fmtInt(lot.gold_total)} 金
            <span class="subline" style="color:var(--teal)">净赚 +${lot.net_profit} ${esc(baseName)}</span>
          </td>
          <td>
            <span class="num-strong">${fmtNum(r.adj_gold_eff, 2)}</span>
            <span class="subline">原始 ${fmtNum(r.raw_gold_eff, 2)} / 成交率 ${Math.round(r.fill_prob * 100)}%</span>
          </td>
          <td class="mono">
            ${fmtNum(r.est_fill_minutes, 1)} 分钟
            <span class="subline">≈ ${fmtNum(r.hourly_slot_profit, 2)} ${esc(baseName)}/h</span>
          </td>
          <td class="mono">
            ${Math.round(r.active_ratio * 100)}% (${r.active_hours}/${r.window_hours}h)
            <span class="subline">买盘 ${Math.round(r.bid_support_ratio * 100)}% · 趋势 ${r.trend_pct >= 0 ? "+" : ""}${r.trend_pct}%</span>
          </td>
          <td>${tags || '<span class="subline">--</span>'}</td>
        </tr>`;
      })
      .join("");

    tbody.querySelectorAll("tr[data-item-id]").forEach((tr) => {
      tr.addEventListener("click", () => {
        const id = tr.getAttribute("data-item-id");
        const row = rows.find((x) => x.item_id === id);
        if (row) openDetailDrawer(row);
      });
    });
  }

  function renderTriTable() {
    const rows = state.recs?.triangular_pathways || [];
    const tbody = $("tbody-tri");
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--muted);padding:24px;">当前窗口暂无扣税后仍盈利的三跳闭环。</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((r) => {
        const l = r.lot;
        const tags =
          r.tags_pos.map((t) => `<span class="tag tag-pos">${esc(t)}</span>`).join("") +
          r.tags_warn.map((t) => `<span class="tag tag-warn">${esc(t)}</span>`).join("");
        return `<tr>
          <td class="mono">${r.rank}</td>
          <td class="mono" style="color:${safetyColor(r.score_total)};font-weight:700">${r.score_total.toFixed(1)}</td>
          <td>${esc(r.base_name_sc)} → <b>${esc(r.x_name_sc)}</b> → <b>${esc(r.y_name_sc)}</b> → ${esc(r.base_name_sc)}
              <span class="subline">毛倍数 ${r.gross_mult}x · 金税 ${r.x_gold_fee}/${r.y_gold_fee}/${r.base_gold_fee}</span></td>
          <td class="mono">${l.base_in} → ${l.qty_x} → ${l.qty_y} → ${l.base_out}</td>
          <td class="mono">${fmtInt(l.gold_total)} 金 <span class="subline" style="color:var(--teal)">净赚 +${l.net_profit}</span></td>
          <td><span class="num-strong">${fmtNum(r.adj_gold_eff, 2)}</span><span class="subline">原始 ${fmtNum(r.raw_gold_eff, 2)}</span></td>
          <td class="mono">${fmtNum(r.est_fill_minutes, 1)} 分钟</td>
          <td class="mono">${Math.round(r.min_active_ratio * 100)}% ${tags}</td>
        </tr>`;
      })
      .join("");
  }

  function renderDipTable() {
    const rows = state.recs?.dip_pathways || [];
    const tbody = $("tbody-dip");
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--muted);padding:24px;">当前没有满足高流动性且 Z ≤ -1.3 的超跌标的。</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((r) => {
        const l = r.lot;
        const tags =
          r.tags_pos.map((t) => `<span class="tag tag-pos">${esc(t)}</span>`).join("") +
          r.tags_warn.map((t) => `<span class="tag tag-warn">${esc(t)}</span>`).join("");
        return `<tr>
          <td class="mono">${r.rank}</td>
          <td class="mono" style="color:${safetyColor(r.score_total)};font-weight:700">${r.score_total.toFixed(1)}</td>
          <td><strong>${esc(r.name_sc)}</strong><span class="subline">${esc(r.name_en)} · ${r.gold_fee} 金/个</span></td>
          <td class="mono">${fmtNum(r.p_now, 4)} / ${fmtNum(r.median_24h, 4)}</td>
          <td class="mono" style="color:var(--teal)">${r.z_score} <span class="subline">折价 ${r.discount_pct}%</span></td>
          <td class="mono">${l.base_in} → ${l.qty_item} → ${l.base_out}<span class="subline">耗金 ${fmtInt(l.gold_total)}</span></td>
          <td><span class="num-strong">${fmtNum(r.adj_gold_eff, 2)}</span><span class="subline">原始 ${fmtNum(r.raw_gold_eff, 2)}</span></td>
          <td class="mono">${fmtNum(r.est_fill_minutes, 0)}m ${tags}</td>
        </tr>`;
      })
      .join("");
  }

  async function loadRecommendations() {
    $("btn-refresh").disabled = true;
    try {
      const resp = await fetch(`/api/recommendations?${buildParams().toString()}`);
      const data = await resp.json();
      state.recs = data;
      const s = data.summary;
      const b = data.meta.base_name_sc;
      $("kpi-top-eff").textContent = s.spread_count ? `${fmtNum(s.top_adj_gold_eff, 2)} ${b}/万金` : "--";
      $("kpi-top-name").textContent = s.top_name_sc ? `${s.top_name_sc}（综合分 ${s.top_score}）` : "暂无可用标的";
      $("kpi-top-time").textContent = s.spread_count ? `${fmtNum(s.top_est_fill_minutes, 1)} 分钟` : "--";
      $("kpi-top-slot").textContent = s.spread_count ? `单栏位预计 ≈ ${fmtNum(s.top_hourly_slot_profit, 2)} ${b}/小时` : "--";
      $("kpi-counts").textContent = `${s.deep_safe_count} / ${s.pareto_count}`;
      $("kpi-extra-counts").textContent = `总双边 ${s.spread_count} · 三角 ${s.triangular_count} · 超跌 ${s.dip_count}`;

      const rows = filteredSpreadRows();
      renderParetoChart(rows);
      renderSpreadTable(rows);
      renderTriTable();
      renderDipTable();
    } catch (err) {
      toast(`加载失败：${err.message}`, 4500);
    } finally {
      $("btn-refresh").disabled = false;
    }
  }

  function closeDrawer() {
    $("detail-drawer").classList.add("hidden");
    $("drawer-backdrop").classList.add("hidden");
  }

  function renderPairSvg(series, row) {
    const active = series.filter((s) => s.traded && s.p_vwap !== null);
    if (!active.length) return `<p class="pane-note">无成交历史。</p>`;
    const W = 560;
    const H = 220;
    const pad = { l: 50, r: 16, t: 16, b: 30 };
    const pw = W - pad.l - pad.r;
    const ph = H - pad.t - pad.b;

    const allP = active.flatMap((s) => [s.p_min, s.p_vwap, s.p_max]);
    if (row.p_buy_target) allP.push(row.p_buy_target);
    if (row.p_sell_target) allP.push(row.p_sell_target);
    const lo = Math.min(...allP) * 0.94;
    const hi = Math.max(...allP) * 1.06;

    const xOf = (i) => pad.l + (series.length > 1 ? (i / (series.length - 1)) * pw : pw / 2);
    const yOf = (v) => pad.t + ph - ((v - lo) / (hi - lo || 1)) * ph;

    const rangeBars = series
      .map((s, i) => {
        if (!s.traded) return "";
        const x = xOf(i);
        return `<line x1="${x}" y1="${yOf(s.p_max)}" x2="${x}" y2="${yOf(s.p_min)}" stroke="#475569" stroke-width="3" stroke-linecap="round"/>`;
      })
      .join("");

    const vwapPts = series
      .map((s, i) => (s.traded ? `${xOf(i)},${yOf(s.p_vwap)}` : null))
      .filter(Boolean)
      .join(" ");

    const buyLine = row.p_buy_target
      ? `<line x1="${pad.l}" y1="${yOf(row.p_buy_target)}" x2="${pad.l + pw}" y2="${yOf(row.p_buy_target)}" stroke="#34c2a3" stroke-dasharray="4,3"/>`
      : "";
    const sellLine = row.p_sell_target
      ? `<line x1="${pad.l}" y1="${yOf(row.p_sell_target)}" x2="${pad.l + pw}" y2="${yOf(row.p_sell_target)}" stroke="#d9b066" stroke-dasharray="4,3"/>`
      : "";

    const yTicks = 4;
    const yGrid = Array.from({ length: yTicks + 1 }, (_, i) => {
      const v = lo + ((hi - lo) / yTicks) * i;
      const y = yOf(v);
      return `<line x1="${pad.l}" y1="${y}" x2="${pad.l + pw}" y2="${y}" stroke="#232c3d"/>
              <text x="${pad.l - 6}" y="${y + 4}" fill="#93a1b8" font-size="10" text-anchor="end">${fmtNum(v, 3)}</text>`;
    }).join("");

    const xLabels = [0, Math.floor((series.length - 1) / 2), series.length - 1]
      .filter((i, idx, arr) => i >= 0 && arr.indexOf(i) === idx)
      .map((i) => `<text x="${xOf(i)}" y="${H - 8}" fill="#93a1b8" font-size="10" text-anchor="middle">${fmtHour(series[i].hour_ts)}</text>`)
      .join("");

    return `<svg viewBox="0 0 ${W} ${H}">
      ${yGrid}${buyLine}${sellLine}${rangeBars}
      <polyline fill="none" stroke="#58a6ff" stroke-width="2" points="${vwapPts}"/>
      ${xLabels}
    </svg>`;
  }

  function renderVolumeStockSvg(series) {
    const W = 560;
    const H = 130;
    const pad = { l: 50, r: 16, t: 12, b: 22 };
    const pw = W - pad.l - pad.r;
    const ph = H - pad.t - pad.b;
    const maxV = Math.max(1, ...series.map((s) => s.vol_item));
    const bw = Math.max(2, pw / Math.max(1, series.length) - 2);
    const bars = series
      .map((s, i) => {
        const h = (s.vol_item / maxV) * ph;
        const x = pad.l + (i / Math.max(1, series.length)) * pw;
        const color = s.high_stock_base > 0 ? "#34c2a3" : "#e26d6d";
        return `<rect x="${x}" y="${pad.t + ph - h}" width="${bw}" height="${h}" fill="${color}" fill-opacity="0.78">
          <title>${fmtHour(s.hour_ts)} 成交 ${s.vol_item} | 物品盘口 ${s.high_stock_item} | 本位买盘 ${s.high_stock_base}</title>
        </rect>`;
      })
      .join("");
    return `<svg viewBox="0 0 ${W} ${H}">
      <line x1="${pad.l}" y1="${pad.t + ph}" x2="${pad.l + pw}" y2="${pad.t + ph}" stroke="#39465e"/>
      <text x="${pad.l - 6}" y="${pad.t + 10}" fill="#93a1b8" font-size="10" text-anchor="end">${fmtInt(maxV)}</text>
      ${bars}
      <text x="${pad.l}" y="${H - 5}" fill="#93a1b8" font-size="10">青色=该小时存在本位买盘支撑 · 红色=单边缺买盘</text>
    </svg>`;
  }

  async function openDetailDrawer(row) {
    $("drawer-title").textContent = `${row.name_sc} / ${row.name_en}`;
    $("drawer-subtitle").textContent = `${row.category_sc} · 单件金币税 ${row.gold_fee} · 综合评分 ${row.score_total}`;
    $("drawer-body").innerHTML = `<p class="pane-note">加载最近 72 小时盘口明细…</p>`;
    $("drawer-backdrop").classList.remove("hidden");
    $("detail-drawer").classList.remove("hidden");

    const params = new URLSearchParams({
      league: $("ctrl-league").value,
      item_id: row.item_id,
      base: $("ctrl-base").value,
      hours: "72",
    });
    const resp = await fetch(`/api/pair?${params.toString()}`);
    const data = await resp.json();
    const lot = row.lot;
    const baseName = state.recs?.meta?.base_name_sc || "本位";

    $("drawer-body").innerHTML = `
      <div class="checklist">
        <h4>游戏内实盘整数挂单清单（双腿已计金税）</h4>
        <ol>
          <li><strong>第 1 腿（低吸）：</strong>我需要 <b>${lot.qty_item}</b> 个 ${esc(row.name_sc)}，我拥有 <b>${lot.base_in}</b> 个 ${esc(baseName)}（折合均价 ${fmtNum(lot.eff_buy_price, 4)}，耗金 <b>${fmtInt(lot.gold_leg1)}</b>）。</li>
          <li><strong>第 2 腿（高抛）：</strong>我需要 <b>${lot.base_out}</b> 个 ${esc(baseName)}，我拥有 <b>${lot.qty_item}</b> 个 ${esc(row.name_sc)}（折合均价 ${fmtNum(lot.eff_sell_price, 4)}，耗金 <b>${fmtInt(lot.gold_leg2)}</b>）。</li>
          <li><strong>本轮总账：</strong>总耗金 <b>${fmtInt(lot.gold_total)}</b> · 净赚 <b>+${lot.net_profit} ${esc(baseName)}</b> · 风险调整 <b>${fmtNum(row.adj_gold_eff, 2)} ${esc(baseName)}/万金</b>（原始 ${fmtNum(row.raw_gold_eff, 2)}）。</li>
        </ol>
      </div>
      <div>
        <div class="kpi-label">72 小时价格区间与建议挂单线（青虚线=买 · 金虚线=卖 · 蓝线=VWAP）</div>
        <div class="svg-wrap">${renderPairSvg(data.series || [], row)}</div>
      </div>
      <div>
        <div class="kpi-label">72 小时成交量（单位：${esc(row.name_sc)}）与买盘深度标记</div>
        <div class="svg-wrap">${renderVolumeStockSvg(data.series || [])}</div>
      </div>
      <div class="bt-card">
        <div class="bt-stats">
          <span>金币效率分：<b>${row.score_gold}</b></span>
          <span>周转速度分：<b>${row.score_speed}</b></span>
          <span>安全稳健分：<b>${row.score_safety}</b></span>
          <span>省心易挂分：<b>${row.score_ease}</b></span>
          <span>连续成交率：<b>${Math.round(row.active_ratio * 100)}%</b></span>
          <span>双边深盘率：<b>${Math.round(row.two_sided_ratio * 100)}%</b></span>
          <span>价格波动 CV：<b>${row.vwap_cv}</b></span>
          <span>区间趋势：<b>${row.trend_pct >= 0 ? "+" : ""}${row.trend_pct}%</b></span>
        </div>
      </div>
    `;
  }

  function renderBacktestSvg(sSeries, nSeries) {
    if (!sSeries.length) return `<p class="pane-note">无回测曲线数据。</p>`;
    const W = 1120;
    const H = 260;
    const pad = { l: 64, r: 24, t: 20, b: 34 };
    const pw = W - pad.l - pad.r;
    const ph = H - pad.t - pad.b;

    const allY = [...sSeries.map((p) => p.cum_profit), ...nSeries.map((p) => p.cum_profit), 0];
    const lo = Math.min(...allY);
    const hi = Math.max(...allY);
    const span = hi - lo || 1;
    const xOf = (i) => pad.l + (sSeries.length > 1 ? (i / (sSeries.length - 1)) * pw : pw / 2);
    const yOf = (v) => pad.t + ph - ((v - lo) / span) * ph;

    const ptsS = sSeries.map((p, i) => `${xOf(i)},${yOf(p.cum_profit)}`).join(" ");
    const ptsN = nSeries.map((p, i) => `${xOf(i)},${yOf(p.cum_profit)}`).join(" ");
    const zeroY = yOf(0);

    return `<svg viewBox="0 0 ${W} ${H}">
      <line x1="${pad.l}" y1="${zeroY}" x2="${pad.l + pw}" y2="${zeroY}" stroke="#475569" stroke-dasharray="4,4"/>
      <polyline fill="none" stroke="#34c2a3" stroke-width="2.4" points="${ptsS}"/>
      <polyline fill="none" stroke="#e26d6d" stroke-width="2" stroke-dasharray="5,3" points="${ptsN}"/>
      <text x="${pad.l - 8}" y="${pad.t + 10}" fill="#93a1b8" font-size="11" text-anchor="end">${fmtNum(hi, 1)}</text>
      <text x="${pad.l - 8}" y="${pad.t + ph}" fill="#93a1b8" font-size="11" text-anchor="end">${fmtNum(lo, 1)}</text>
      <text x="${pad.l}" y="${H - 10}" fill="#93a1b8" font-size="11">${fmtHour(sSeries[0].hour_ts)}</text>
      <text x="${pad.l + pw}" y="${H - 10}" fill="#93a1b8" font-size="11" text-anchor="end">${fmtHour(sSeries[sSeries.length - 1].hour_ts)}</text>
      <text x="${pad.l + 12}" y="${pad.t + 16}" fill="#34c2a3" font-size="12">● 多因子综合策略累计净利</text>
      <text x="${pad.l + 200}" y="${pad.t + 16}" fill="#e26d6d" font-size="12">-- 单纯追最高纸面收益累计净利</text>
    </svg>`;
  }

  async function runBacktest() {
    $("btn-backtest").disabled = true;
    try {
      const p = new URLSearchParams({
        league: $("ctrl-league").value,
        base: $("ctrl-base").value,
        gold: $("ctrl-gold").value,
        capital: $("ctrl-capital").value,
        window: $("ctrl-window").value,
        profile: $("ctrl-profile").value,
        spread_capture: String(Number($("ctrl-spread").value) / 100),
        top_k: $("bt-topk").value,
      });
      const resp = await fetch(`/api/backtest?${p.toString()}`);
      const data = await resp.json();
      if (!data.ok) {
        $("bt-summary").innerHTML = `<div class="bt-card">${esc(data.error)}</div>`;
        $("bt-chart").innerHTML = "";
        return;
      }
      const s = data.strategy;
      const n = data.naive_max_return;
      const b = data.base_name_sc;
      $("bt-summary").innerHTML = `
        <div class="bt-card" style="border-color:rgba(52,194,163,0.45)">
          <h4 style="color:var(--teal)">多因子综合策略（${esc(data.profile)} · ${data.eval_hours}h）</h4>
          <div class="bt-stats">
            <span>实际每万金净利：<b style="color:var(--gold)">${fmtNum(s.realized_per_10k_gold, 2)} ${esc(b)}</b></span>
            <span>累计净利：<b>${fmtNum(s.total_net_profit_base, 1)} ${esc(b)}</b></span>
            <span>双腿完整成交率：<b>${(s.both_legs_fill_rate * 100).toFixed(1)}%</b></span>
            <span>撤单损耗金税占比：<b>${s.forfeited_gold_pct.toFixed(1)}%</b></span>
            <span>总耗金：<b>${fmtInt(s.total_gold_spent)}</b></span>
            <span>最大回撤：<b>${fmtNum(s.max_drawdown, 1)} ${esc(b)}</b></span>
          </div>
        </div>
        <div class="bt-card" style="border-color:rgba(226,109,109,0.4)">
          <h4 style="color:var(--danger)">对照：盲目追最高纸面收益（Naive Max）</h4>
          <div class="bt-stats">
            <span>实际每万金净利：<b>${fmtNum(n.realized_per_10k_gold, 2)} ${esc(b)}</b></span>
            <span>累计净利：<b>${fmtNum(n.total_net_profit_base, 1)} ${esc(b)}</b></span>
            <span>双腿完整成交率：<b>${(n.both_legs_fill_rate * 100).toFixed(1)}%</b></span>
            <span>撤单损耗金税占比：<b>${n.forfeited_gold_pct.toFixed(1)}%</b></span>
            <span>总耗金：<b>${fmtInt(n.total_gold_spent)}</b></span>
            <span>最大回撤：<b>${fmtNum(n.max_drawdown, 1)} ${esc(b)}</b></span>
          </div>
        </div>
      `;
      $("bt-chart").innerHTML = renderBacktestSvg(s.series || [], n.series || []);
      state.backtestLoaded = true;
    } finally {
      $("btn-backtest").disabled = false;
    }
  }

  async function syncCdn() {
    $("btn-sync").disabled = true;
    toast("正在增量同步官方 CDN 小时快照…", 5000);
    try {
      const resp = await fetch("/api/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ hours: 24 }),
      });
      const data = await resp.json();
      const s = data.sync;
      toast(`同步完成：新增 ${s.fetched} 小时，已存在 ${s.already_synced} 小时${s.errors.length ? `，错误 ${s.errors.length}` : ""}`, 4500);
      await loadStatus();
      await loadRecommendations();
    } catch (err) {
      toast(`同步失败：${err.message}`, 4500);
    } finally {
      $("btn-sync").disabled = false;
    }
  }

  function bindEvents() {
    $("btn-refresh").addEventListener("click", loadRecommendations);
    $("btn-sync").addEventListener("click", syncCdn);
    $("btn-backtest").addEventListener("click", runBacktest);
    $("btn-close-drawer").addEventListener("click", closeDrawer);
    $("drawer-backdrop").addEventListener("click", closeDrawer);

    ["ctrl-league", "ctrl-base", "ctrl-window", "ctrl-category"].forEach((id) => {
      $(id).addEventListener("change", loadRecommendations);
    });
    $("ctrl-profile").addEventListener("change", () => {
      applyProfileWeights($("ctrl-profile").value);
      loadRecommendations();
    });
    ["w-gold", "w-speed", "w-safety", "w-ease"].forEach((id) => {
      $(id).addEventListener("input", () => {
        state.weightsDirty = true;
        syncWeightLabels();
      });
    });
    $("ctrl-spread").addEventListener("input", syncWeightLabels);
    $("ctrl-search").addEventListener("input", () => {
      const rows = filteredSpreadRows();
      renderParetoChart(rows);
      renderSpreadTable(rows);
    });

    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.getAttribute("data-tab");
        document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === `tab-${key}`));
        if (key === "backtest" && !state.backtestLoaded) runBacktest();
      });
    });
  }

  async function init() {
    bindEvents();
    await loadStatus();
    await loadRecommendations();
  }

  init();
})();
