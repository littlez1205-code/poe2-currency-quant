"""Multi-factor Gold-to-Currency conversion strategies and composite scoring engine."""
from __future__ import annotations

import math
import statistics
from collections import defaultdict
from typing import Any

from .metadata import MetadataCatalog
from .pricing import OrientedBar, orient_bar, resolve_hourly_prices, rolling_item_stats
from .storage import RawBar

PRESET_PROFILES: dict[str, dict[str, Any]] = {
    "balanced": {
        "key": "balanced",
        "label": "均衡推荐",
        "desc": "兼顾风险调整后金币效率、周转耗时与盘口安全性",
        "weights": {"gold": 0.35, "speed": 0.25, "safety": 0.28, "ease": 0.12},
    },
    "fast": {
        "key": "fast",
        "label": "快速周转",
        "desc": "优先高频秒成、单栏位小时收益高、资金不积压的标的",
        "weights": {"gold": 0.22, "speed": 0.45, "safety": 0.23, "ease": 0.10},
    },
    "gold_max": {
        "key": "gold_max",
        "label": "极致省金",
        "desc": "在安全门槛内最大化每万金币换取的净通货收益",
        "weights": {"gold": 0.55, "speed": 0.12, "safety": 0.25, "ease": 0.08},
    },
    "low_capital": {
        "key": "low_capital",
        "label": "小本金稳健",
        "desc": "优先低门槛、成交确定性高、下跌风险低的置换路径",
        "weights": {"gold": 0.28, "speed": 0.25, "safety": 0.27, "ease": 0.20},
    },
}


def _clip(lo: float, hi: float, val: float) -> float:
    return max(lo, min(hi, val))


def normalize_weights(
    profile: str = "balanced",
    custom_weights: dict[str, float] | None = None,
) -> dict[str, float]:
    base = dict((PRESET_PROFILES.get(profile) or PRESET_PROFILES["balanced"])["weights"])
    if custom_weights:
        for k in ("gold", "speed", "safety", "ease"):
            if k in custom_weights and custom_weights[k] is not None:
                base[k] = max(0.0, float(custom_weights[k]))
    total = sum(base.values())
    if total <= 0:
        return dict(PRESET_PROFILES["balanced"]["weights"])
    return {k: v / total for k, v in base.items()}


def _build_pair_series(bars: list[RawBar], window_hours: list[int]) -> dict[tuple[str, str], list[OrientedBar]]:
    """Index oriented bars keyed by (item_x, quote_q) within window_hours."""
    allowed = set(window_hours)
    by_pair: dict[tuple[str, str], list[OrientedBar]] = defaultdict(list)
    for b in bars:
        if b.hour_ts not in allowed:
            continue
        oa = orient_bar(b, b.item_a)
        ob = orient_bar(b, b.item_b)
        if oa:
            by_pair[(oa.target, oa.quote)].append(oa)
        if ob:
            by_pair[(ob.target, ob.quote)].append(ob)
    for lst in by_pair.values():
        lst.sort(key=lambda x: x.hour_ts)
    return by_pair


def _percentile_scores(values: list[float]) -> list[float]:
    if not values:
        return []
    n = len(values)
    if n == 1:
        return [80.0]
    order = sorted((v, i) for i, v in enumerate(values))
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and order[j + 1][0] == order[i][0]:
            j += 1
        avg_rank = (i + j) / 2.0
        score = 100.0 * (avg_rank / (n - 1))
        for k in range(i, j + 1):
            ranks[order[k][1]] = score
        i = j + 1
    return ranks


def _log_normalize_scores(values: list[float]) -> list[float]:
    if not values:
        return []
    logs = [math.log1p(max(0.0, v)) for v in values]
    lo, hi = min(logs), max(logs)
    if hi - lo <= 1e-9:
        return [75.0 if v > 0 else 0.0 for v in values]
    return [100.0 * (x - lo) / (hi - lo) for x in logs]


def _candidate_integer_qs(q_max: int) -> list[int]:
    if q_max <= 0:
        return []
    if q_max <= 120:
        return list(range(1, q_max + 1))
    qs = set(range(1, 41))
    # Logarithmic + uniform coverage across [41, q_max]
    for k in range(1, 61):
        qs.add(max(1, int(round(40 * ((q_max / 40.0) ** (k / 60.0))))))
    for step in (1, 2, 5, 10, 25, 50, 100):
        v = step
        while v <= q_max and len(qs) < 220:
            qs.add(v)
            v += max(step, q_max // 45)
    qs.add(q_max)
    return sorted(q for q in qs if 1 <= q <= q_max)


def plan_integer_lot(
    p_buy: float,
    p_sell: float,
    g_item: int,
    g_base: int,
    gold_budget: int,
    capital_budget: float,
    hourly_rate_x: float,
    max_target_fill_minutes: float = 90.0,
) -> dict[str, Any] | None:
    """Find an executable integer (I Want, I Have) round-trip lot respecting gold & capital budgets."""
    if p_buy <= 0 or p_sell <= p_buy or g_item <= 0 or g_base <= 0:
        return None
    g_unit_est = g_item + p_sell * g_base
    if g_unit_est <= 0:
        return None
    vol_cap = max(1, int(round(max(1.0, hourly_rate_x) * 0.30)))
    q_cap = int(
        min(
            5000,
            gold_budget // max(1, int(math.floor(g_unit_est))),
            max(1, int(math.floor(capital_budget / p_buy))),
            vol_cap,
        )
    )
    if q_cap < 1:
        return None

    best_fast: tuple[float, dict[str, Any]] | None = None
    best_any: tuple[float, dict[str, Any]] | None = None

    for q in _candidate_integer_qs(q_cap):
        b_in = max(1, int(math.ceil(q * p_buy - 1e-9)))
        b_out = int(math.floor(q * p_sell + 1e-9))
        if b_out <= b_in or b_in > capital_budget:
            continue
        gold_leg1 = q * g_item
        gold_leg2 = b_out * g_base
        gold_total = gold_leg1 + gold_leg2
        if gold_total <= 0 or gold_total > gold_budget:
            continue
        net_profit = b_out - b_in
        raw_gold_eff = net_profit / gold_total * 10000.0
        est_fill_min = round(60.0 * (q / max(0.1, 0.15 * hourly_rate_x)) * 2.0, 1)
        cand = {
            "qty_item": q,
            "base_in": b_in,
            "base_out": b_out,
            "net_profit": net_profit,
            "roi_pct": net_profit / b_in * 100.0,
            "gold_leg1": gold_leg1,
            "gold_leg2": gold_leg2,
            "gold_total": gold_total,
            "raw_gold_eff": raw_gold_eff,
            "est_fill_minutes": est_fill_min,
            "eff_buy_price": b_in / q,
            "eff_sell_price": b_out / q,
        }
        # Utility favors high gold efficiency plus meaningful integer batch size without stalling slots.
        util = raw_gold_eff * (1.0 + 0.12 * math.log1p(net_profit))
        if best_any is None or util > best_any[0]:
            best_any = (util, cand)
        if est_fill_min <= max_target_fill_minutes:
            if best_fast is None or util > best_fast[0]:
                best_fast = (util, cand)

    if best_fast is not None:
        return best_fast[1]
    if best_any is not None:
        return best_any[1]
    return None


def _mark_pareto(items: list[dict[str, Any]], safety_floor: float = 55.0) -> None:
    """Mark non-dominated (est_fill_minutes ASC, adj_gold_eff DESC) points among safe candidates."""
    for it in items:
        it["is_pareto"] = False
    eligible = [it for it in items if it["score_safety"] >= safety_floor and it["adj_gold_eff"] > 0]
    eligible.sort(key=lambda x: (x["est_fill_minutes"], -x["adj_gold_eff"]))
    best_eff = -1.0
    for it in eligible:
        if it["adj_gold_eff"] > best_eff + 1e-9:
            it["is_pareto"] = True
            best_eff = it["adj_gold_eff"]


def _apply_composite_scores(items: list[dict[str, Any]], weights: dict[str, float]) -> None:
    if not items:
        return
    gold_scores = _log_normalize_scores([x["adj_gold_eff"] for x in items])
    slot_scores = _percentile_scores([x["hourly_slot_profit"] for x in items])
    adj_effs_sorted = sorted(x["adj_gold_eff"] for x in items)
    top_q_eff = adj_effs_sorted[int(0.75 * (len(adj_effs_sorted) - 1))] if adj_effs_sorted else 0.0

    for x, g_sc, s_pct in zip(items, gold_scores, slot_scores):
        time_curve = 100.0 * math.exp(-max(0.0, x["est_fill_minutes"] - 10.0) / 55.0)
        score_gold = round(g_sc, 1)
        score_speed = round(_clip(0.0, 100.0, 0.55 * time_curve + 0.45 * s_pct), 1)
        score_safety = round(x["score_safety"], 1)
        score_ease = round(x["score_ease"], 1)
        composite = (
            weights["gold"] * score_gold
            + weights["speed"] * score_speed
            + weights["safety"] * score_safety
            + weights["ease"] * score_ease
        )
        x["score_gold"] = score_gold
        x["score_speed"] = score_speed
        x["score_safety"] = score_safety
        x["score_ease"] = score_ease
        x["score_total"] = round(composite, 1)
        if x["adj_gold_eff"] >= top_q_eff and top_q_eff > 0 and "高金效比" not in x["tags_pos"]:
            x["tags_pos"].append("高金效比")

    _mark_pareto(items, safety_floor=55.0)
    items.sort(key=lambda x: (-x["score_total"], -x["adj_gold_eff"], x["est_fill_minutes"]))
    for rank, x in enumerate(items, start=1):
        x["rank"] = rank


def _evaluate_pair_metrics(
    active: list[OrientedBar],
    window_len: int,
    spread_capture: float,
    g_item: int,
    g_base: int,
    gold_budget: int,
    capital_budget: float,
) -> dict[str, Any] | None:
    if len(active) < max(2, window_len // 4):
        return None
    down_ratios = [max(0.0, (h.p_vwap - h.p_min) / h.p_vwap) for h in active if h.p_vwap and h.p_min]
    up_ratios = [max(0.0, (h.p_max - h.p_vwap) / h.p_vwap) for h in active if h.p_vwap and h.p_max]
    if not down_ratios or not up_ratios:
        return None

    med_down = min(0.45, statistics.median(down_ratios))
    med_up = min(0.45, statistics.median(up_ratios))
    recent = active[-3:]
    sum_t = sum(h.vol_target for h in recent)
    sum_q = sum(h.vol_quote for h in recent)
    vwap_3h = (sum_q / sum_t) if sum_t > 0 else float(active[-1].p_vwap)
    p_ref = 0.7 * float(active[-1].p_vwap) + 0.3 * vwap_3h
    p_buy = p_ref * (1.0 - spread_capture * med_down)
    p_sell = p_ref * (1.0 + spread_capture * med_up)
    if p_buy <= 0 or p_sell <= p_buy:
        return None

    total_vol_x = sum(h.vol_target for h in active)
    hourly_rate_x = total_vol_x / max(1, window_len)
    lot = plan_integer_lot(
        p_buy=p_buy,
        p_sell=p_sell,
        g_item=g_item,
        g_base=g_base,
        gold_budget=gold_budget,
        capital_budget=capital_budget,
        hourly_rate_x=hourly_rate_x,
    )
    if lot is None:
        return None

    active_ratio = len(active) / max(1, window_len)
    bid_support_ratio = sum(1 for h in active if h.high_stock_quote > 0) / len(active)
    ask_supply_ratio = sum(1 for h in active if h.high_stock_target > 0) / len(active)
    two_sided_ratio = sum(
        1 for h in active if h.high_stock_target > 0 and h.high_stock_quote > 0
    ) / len(active)
    spread_persistence = sum(1 for h in active if h.p_max and h.p_min and h.p_max > h.p_min * 1.01) / len(active)

    vwaps = [float(h.p_vwap) for h in active if h.p_vwap]
    mean_v = statistics.mean(vwaps)
    std_v = statistics.pstdev(vwaps) if len(vwaps) > 1 else 0.0
    vwap_cv = std_v / mean_v if mean_v > 0 else 0.0

    mid = max(1, len(active) // 2)
    early_slice = active[:mid]
    late_slice = active[mid:]
    early_t = sum(h.vol_target for h in early_slice)
    late_t = sum(h.vol_target for h in late_slice)
    vwap_early = sum(h.vol_quote for h in early_slice) / early_t if early_t > 0 else vwaps[0]
    vwap_late = sum(h.vol_quote for h in late_slice) / late_t if late_t > 0 else vwaps[-1]
    trend_pct = (vwap_late - vwap_early) / vwap_early if vwap_early > 0 else 0.0

    fill_prob = _clip(
        0.15,
        0.96,
        (0.35 * active_ratio + 0.30 * two_sided_ratio + 0.35 * spread_persistence)
        * (1.0 - max(0.0, -trend_pct) * 1.5)
        / (1.0 + vwap_cv * 1.2),
    )
    adverse_loss = lot["base_in"] * (max(0.0, -trend_pct) * 0.6 + vwap_cv * 0.25)
    expected_net_profit = fill_prob * lot["net_profit"] - (1.0 - fill_prob) * adverse_loss
    adj_gold_eff = max(0.0, expected_net_profit) / lot["gold_total"] * 10000.0
    hourly_slot_profit = max(0.0, expected_net_profit) / max(0.25, lot["est_fill_minutes"] / 60.0)

    score_safety = 100.0 * _clip(
        0.0,
        1.0,
        0.30 * active_ratio
        + 0.25 * two_sided_ratio
        + 0.20 * spread_persistence
        + 0.25 * math.exp(-3.0 * max(0.0, -trend_pct) - 2.0 * vwap_cv),
    )
    score_ease = 100.0 * _clip(
        0.0,
        1.0,
        0.45 * (1.0 - 0.5 * (lot["base_in"] / max(1.0, capital_budget)))
        + 0.35 * fill_prob
        + 0.20 * min(1.0, lot["gold_total"] / max(5000.0, 0.25 * gold_budget)),
    )

    tags_warn: list[str] = []
    tags_pos: list[str] = []
    if bid_support_ratio < 0.5:
        tags_warn.append("单边缺买盘")
    if trend_pct < -0.08:
        tags_warn.append("下跌接刀风险")
    if active_ratio < 0.6:
        tags_warn.append("低频断档")
    if vwap_cv > 0.20:
        tags_warn.append("高波动虚高价差")
    if lot["est_fill_minutes"] > 90:
        tags_warn.append("周转偏慢")

    if two_sided_ratio >= 0.85 and hourly_rate_x >= 10:
        tags_pos.append("双边深盘")
    if lot["est_fill_minutes"] <= 20 and active_ratio >= 0.9:
        tags_pos.append("高频秒成")

    return {
        "p_ref": round(p_ref, 4),
        "p_buy_target": round(p_buy, 4),
        "p_sell_target": round(p_sell, 4),
        "med_down_pct": round(med_down * 100.0, 2),
        "med_up_pct": round(med_up * 100.0, 2),
        "hourly_rate_x": round(hourly_rate_x, 2),
        "active_hours": len(active),
        "window_hours": window_len,
        "active_ratio": round(active_ratio, 3),
        "bid_support_ratio": round(bid_support_ratio, 3),
        "ask_supply_ratio": round(ask_supply_ratio, 3),
        "two_sided_ratio": round(two_sided_ratio, 3),
        "spread_persistence": round(spread_persistence, 3),
        "trend_pct": round(trend_pct * 100.0, 2),
        "vwap_cv": round(vwap_cv, 3),
        "fill_prob": round(fill_prob, 3),
        "expected_net_profit": round(expected_net_profit, 2),
        "adj_gold_eff": round(adj_gold_eff, 2),
        "raw_gold_eff": round(lot["raw_gold_eff"], 2),
        "hourly_slot_profit": round(hourly_slot_profit, 2),
        "roi_pct": round(lot["roi_pct"], 2),
        "lot": lot,
        "est_fill_minutes": lot["est_fill_minutes"],
        "score_safety": score_safety,
        "score_ease": score_ease,
        "tags_warn": tags_warn,
        "tags_pos": tags_pos,
        "latest_stock_item": active[-1].high_stock_target,
        "latest_stock_base": active[-1].high_stock_quote,
    }


def rank_spread_pathways(
    bars: list[RawBar],
    window_hours: list[int],
    catalog: MetadataCatalog,
    base_currency_id: str,
    gold_budget: int = 50000,
    capital_budget: float = 100.0,
    spread_capture: float = 0.55,
    profile: str = "balanced",
    custom_weights: dict[str, float] | None = None,
    category_filter: str = "",
) -> list[dict[str, Any]]:
    base_meta = catalog.get(base_currency_id)
    if not base_meta.fee_known:
        return []
    weights = normalize_weights(profile, custom_weights)
    by_pair = _build_pair_series(bars, window_hours)
    results: list[dict[str, Any]] = []

    for (item_id, quote_id), series in by_pair.items():
        if quote_id != base_currency_id or item_id == base_currency_id:
            continue
        meta = catalog.get(item_id)
        if not meta.fee_known:
            continue
        if category_filter and meta.category_id != category_filter:
            continue
        active = [h for h in series if h.traded]
        ev = _evaluate_pair_metrics(
            active=active,
            window_len=len(window_hours),
            spread_capture=spread_capture,
            g_item=meta.gold_fee,
            g_base=base_meta.gold_fee,
            gold_budget=gold_budget,
            capital_budget=capital_budget,
        )
        if ev is None:
            continue
        results.append(
            {
                "strategy": "spread",
                "item_id": item_id,
                "name_sc": meta.name_sc,
                "name_tc": meta.name_tc,
                "name_en": meta.name_en,
                "category_id": meta.category_id,
                "category_sc": meta.category_sc,
                "gold_fee": meta.gold_fee,
                "base_id": base_currency_id,
                "base_name_sc": base_meta.name_sc,
                "base_gold_fee": base_meta.gold_fee,
                **ev,
            }
        )

    _apply_composite_scores(results, weights)
    return results


def rank_triangular_pathways(
    bars: list[RawBar],
    window_hours: list[int],
    catalog: MetadataCatalog,
    base_currency_id: str,
    gold_budget: int = 50000,
    capital_budget: float = 100.0,
    profile: str = "balanced",
    custom_weights: dict[str, float] | None = None,
    limit: int = 60,
) -> list[dict[str, Any]]:
    """Scan 3-leg cycles B -> X -> Y -> B deducting all three GoldPurchaseFee legs."""
    base_meta = catalog.get(base_currency_id)
    if not base_meta.fee_known:
        return []
    weights = normalize_weights(profile, custom_weights)
    by_pair = _build_pair_series(bars, window_hours)

    # Summarize recent edges: (from_id, to_id) -> {rate_to_per_from, hourly_vol_to, active_hours, cv}
    edges: dict[tuple[str, str], dict[str, Any]] = {}
    adj: dict[str, list[str]] = defaultdict(list)
    window_len = max(1, len(window_hours))

    for (target, quote), series in by_pair.items():
        active = [h for h in series if h.traded]
        if len(active) < max(2, window_len // 3):
            continue
        t_meta = catalog.get(target)
        q_meta = catalog.get(quote)
        if not t_meta.fee_known or not q_meta.fee_known:
            continue
        # Edge: spend quote -> receive target
        ratios = [h.vol_target / h.vol_quote for h in active if h.vol_quote > 0]
        if not ratios:
            continue
        med_rate = statistics.median(ratios)
        mean_r = statistics.mean(ratios)
        cv = (statistics.pstdev(ratios) / mean_r) if len(ratios) > 1 and mean_r > 0 else 0.0
        vol_target_hr = sum(h.vol_target for h in active) / window_len
        edges[(quote, target)] = {
            "rate": med_rate,
            "hourly_vol_to": vol_target_hr,
            "active_hours": len(active),
            "active_ratio": len(active) / window_len,
            "cv": cv,
            "last_stock_to": active[-1].high_stock_target,
        }
        adj[quote].append(target)

    results: list[dict[str, Any]] = []
    for x in adj.get(base_currency_id, ()):
        if x == base_currency_id:
            continue
        e1 = edges.get((base_currency_id, x))
        if not e1:
            continue
        mx = catalog.get(x)
        for y in adj.get(x, ()):
            if y == base_currency_id or y == x:
                continue
            e2 = edges.get((x, y))
            e3 = edges.get((y, base_currency_id))
            if not e2 or not e3:
                continue
            gross_mult = e1["rate"] * e2["rate"] * e3["rate"]
            if gross_mult <= 1.005 or gross_mult > 5.0:
                continue
            my = catalog.get(y)

            # Determine max executable integer starting base amount b_in.
            cap_by_vol_x = e1["hourly_vol_to"] * 0.10 / max(1e-9, e1["rate"])
            cap_by_vol_y = e2["hourly_vol_to"] * 0.10 / max(1e-9, e1["rate"] * e2["rate"])
            cap_by_vol_b = e3["hourly_vol_to"] * 0.10 / max(1e-9, gross_mult)
            gold_per_b = e1["rate"] * mx.gold_fee + e1["rate"] * e2["rate"] * my.gold_fee + gross_mult * base_meta.gold_fee
            if gold_per_b <= 0:
                continue
            b_in_max = int(
                min(
                    5000,
                    capital_budget,
                    gold_budget // max(1, int(math.ceil(gold_per_b))),
                    max(1, int(round(min(cap_by_vol_x, cap_by_vol_y, cap_by_vol_b)))),
                )
            )
            if b_in_max < 1:
                continue

            # Test a handful of integer b_in values to pick best realized integer cycle.
            best_lot = None
            for b_in in _candidate_integer_qs(b_in_max):
                q_x = int(math.floor(b_in * e1["rate"] + 1e-9))
                if q_x < 1:
                    continue
                q_y = int(math.floor(q_x * e2["rate"] + 1e-9))
                if q_y < 1:
                    continue
                b_out = int(math.floor(q_y * e3["rate"] + 1e-9))
                if b_out <= b_in:
                    continue
                gold_total = q_x * mx.gold_fee + q_y * my.gold_fee + b_out * base_meta.gold_fee
                if gold_total <= 0 or gold_total > gold_budget:
                    continue
                net_profit = b_out - b_in
                raw_eff = net_profit / gold_total * 10000.0
                if best_lot is None or raw_eff > best_lot["raw_gold_eff"]:
                    leg_mins = [
                        60.0 * (q_x / max(0.1, 0.10 * e1["hourly_vol_to"])),
                        60.0 * (q_y / max(0.1, 0.10 * e2["hourly_vol_to"])),
                        60.0 * (b_out / max(0.1, 0.10 * e3["hourly_vol_to"])),
                    ]
                    est_min = round(sum(leg_mins) * 1.5, 1)
                    best_lot = {
                        "base_in": b_in,
                        "qty_x": q_x,
                        "qty_y": q_y,
                        "base_out": b_out,
                        "net_profit": net_profit,
                        "roi_pct": net_profit / b_in * 100.0,
                        "gold_leg1": q_x * mx.gold_fee,
                        "gold_leg2": q_y * my.gold_fee,
                        "gold_leg3": b_out * base_meta.gold_fee,
                        "gold_total": gold_total,
                        "raw_gold_eff": raw_eff,
                        "est_fill_minutes": est_min,
                    }
            if best_lot is None:
                continue

            min_active = min(e1["active_ratio"], e2["active_ratio"], e3["active_ratio"])
            avg_cv = (e1["cv"] + e2["cv"] + e3["cv"]) / 3.0
            fill_prob = _clip(0.15, 0.90, min_active * 0.85 / (1.0 + avg_cv * 2.0))
            adverse_loss = best_lot["base_in"] * min(0.5, avg_cv * 0.4)
            expected_profit = fill_prob * best_lot["net_profit"] - (1.0 - fill_prob) * adverse_loss
            adj_gold_eff = max(0.0, expected_profit) / best_lot["gold_total"] * 10000.0
            hourly_slot_profit = max(0.0, expected_profit) / max(0.25, best_lot["est_fill_minutes"] / 60.0)
            score_safety = 100.0 * _clip(0.0, 1.0, 0.55 * min_active + 0.45 * math.exp(-3.0 * avg_cv))
            score_ease = 100.0 * _clip(0.0, 1.0, 0.5 * fill_prob + 0.5 * (1.0 - 0.5 * (best_lot["base_in"] / max(1.0, capital_budget))))

            tags_warn: list[str] = []
            tags_pos: list[str] = []
            if min_active < 0.65:
                tags_warn.append("低频断档")
            if avg_cv > 0.15:
                tags_warn.append("三跳滑点风险")
            if best_lot["est_fill_minutes"] > 120:
                tags_warn.append("周转偏慢")
            if gross_mult > 1.35:
                tags_warn.append("疑似失真价差")
            if min_active >= 0.85 and avg_cv < 0.08:
                tags_pos.append("三腿稳定")

            results.append(
                {
                    "strategy": "triangular",
                    "item_id": f"{base_currency_id}->{x}->{y}",
                    "x_id": x,
                    "x_name_sc": mx.name_sc,
                    "x_name_en": mx.name_en,
                    "x_gold_fee": mx.gold_fee,
                    "y_id": y,
                    "y_name_sc": my.name_sc,
                    "y_name_en": my.name_en,
                    "y_gold_fee": my.gold_fee,
                    "base_id": base_currency_id,
                    "base_name_sc": base_meta.name_sc,
                    "base_gold_fee": base_meta.gold_fee,
                    "gross_mult": round(gross_mult, 4),
                    "min_active_ratio": round(min_active, 3),
                    "avg_cv": round(avg_cv, 3),
                    "fill_prob": round(fill_prob, 3),
                    "expected_net_profit": round(expected_profit, 2),
                    "raw_gold_eff": round(best_lot["raw_gold_eff"], 2),
                    "adj_gold_eff": round(adj_gold_eff, 2),
                    "hourly_slot_profit": round(hourly_slot_profit, 2),
                    "est_fill_minutes": best_lot["est_fill_minutes"],
                    "roi_pct": round(best_lot["roi_pct"], 2),
                    "lot": best_lot,
                    "score_safety": score_safety,
                    "score_ease": score_ease,
                    "tags_warn": tags_warn,
                    "tags_pos": tags_pos,
                }
            )

    _apply_composite_scores(results, weights)
    return results[:limit]


def rank_dip_pathways(
    bars: list[RawBar],
    all_hours: list[int],
    catalog: MetadataCatalog,
    base_currency_id: str,
    gold_budget: int = 50000,
    capital_budget: float = 100.0,
    profile: str = "balanced",
    custom_weights: dict[str, float] | None = None,
    category_filter: str = "",
) -> list[dict[str, Any]]:
    """Detect liquid currencies trading sharply below their 24h rolling VWAP."""
    base_meta = catalog.get(base_currency_id)
    if not base_meta.fee_known:
        return []
    lookback_24 = all_hours[-24:] if len(all_hours) >= 24 else all_hours
    if len(lookback_24) < 6:
        return []
    weights = normalize_weights(profile, custom_weights)
    hourly_prices, hourly_volumes = resolve_hourly_prices(bars, base_currency_id)
    by_pair = _build_pair_series(bars, lookback_24)
    results: list[dict[str, Any]] = []

    for (item_id, quote_id), series in by_pair.items():
        if quote_id != base_currency_id or item_id == base_currency_id:
            continue
        meta = catalog.get(item_id)
        if not meta.fee_known:
            continue
        if category_filter and meta.category_id != category_filter:
            continue
        active = [h for h in series if h.traded]
        active_ratio = len(active) / max(1, len(lookback_24))
        if active_ratio < 0.75 or len(active) < 6:
            continue
        bid_support = sum(1 for h in active if h.high_stock_quote > 0) / len(active)
        if bid_support < 0.60:
            continue
        stats = rolling_item_stats(hourly_prices, hourly_volumes, item_id, lookback_24)
        z = stats["z_score"]
        if z is None or z > -1.3:
            continue
        p_now = float(active[-1].p_vwap)
        med_24 = statistics.median(float(h.p_vwap) for h in active if h.p_vwap)
        if p_now <= 0 or med_24 <= p_now * 1.06:
            continue

        hourly_rate_x = sum(h.vol_target for h in active) / max(1, len(lookback_24))
        lot = plan_integer_lot(
            p_buy=p_now,
            p_sell=med_24,
            g_item=meta.gold_fee,
            g_base=base_meta.gold_fee,
            gold_budget=gold_budget,
            capital_budget=capital_budget,
            hourly_rate_x=hourly_rate_x,
            max_target_fill_minutes=360.0,
        )
        if lot is None:
            continue

        discount_pct = (med_24 - p_now) / med_24 * 100.0
        cv = float(stats["cv"] or 0.0)
        # Reversion cycles take longer than intrahour flips.
        est_min = round(max(120.0, lot["est_fill_minutes"] * 1.5), 1)
        fill_prob = _clip(0.25, 0.85, 0.65 * active_ratio * math.exp(-0.9 * cv))
        adverse_loss = lot["base_in"] * min(0.4, cv * 0.6)
        expected_profit = fill_prob * lot["net_profit"] - (1.0 - fill_prob) * adverse_loss
        adj_gold_eff = max(0.0, expected_profit) / lot["gold_total"] * 10000.0
        hourly_slot_profit = max(0.0, expected_profit) / max(1.0, est_min / 60.0)
        score_safety = 100.0 * _clip(0.0, 1.0, 0.40 * active_ratio + 0.35 * bid_support + 0.25 * math.exp(-2.0 * cv))
        score_ease = 100.0 * _clip(0.0, 1.0, 0.5 * fill_prob + 0.5 * (1.0 - 0.5 * (lot["base_in"] / max(1.0, capital_budget))))

        tags_warn: list[str] = []
        tags_pos: list[str] = ["统计超跌"]
        if cv > 0.20:
            tags_warn.append("高波动破位风险")
        if z <= -2.0:
            tags_pos.append("极端偏离")

        results.append(
            {
                "strategy": "dip",
                "item_id": item_id,
                "name_sc": meta.name_sc,
                "name_tc": meta.name_tc,
                "name_en": meta.name_en,
                "category_id": meta.category_id,
                "category_sc": meta.category_sc,
                "gold_fee": meta.gold_fee,
                "base_id": base_currency_id,
                "base_name_sc": base_meta.name_sc,
                "p_now": round(p_now, 4),
                "median_24h": round(med_24, 4),
                "z_score": round(z, 2),
                "discount_pct": round(discount_pct, 2),
                "active_ratio": round(active_ratio, 3),
                "bid_support_ratio": round(bid_support, 3),
                "vwap_cv": round(cv, 3),
                "fill_prob": round(fill_prob, 3),
                "expected_net_profit": round(expected_profit, 2),
                "raw_gold_eff": round(lot["raw_gold_eff"], 2),
                "adj_gold_eff": round(adj_gold_eff, 2),
                "hourly_slot_profit": round(hourly_slot_profit, 2),
                "est_fill_minutes": est_min,
                "roi_pct": round(lot["roi_pct"], 2),
                "lot": lot,
                "score_safety": score_safety,
                "score_ease": score_ease,
                "tags_warn": tags_warn,
                "tags_pos": tags_pos,
            }
        )

    _apply_composite_scores(results, weights)
    return results
