"""Passive round-based interval recommendation, order diagnosis, and settlement engine."""
from __future__ import annotations

import math
import statistics
import threading
import time
from collections import OrderedDict, defaultdict
from typing import Any

from . import storage
from .metadata import BASE_CURRENCIES, MetadataCatalog
from .pricing import OrientedBar, orient_bar, resolve_hourly_prices, rolling_item_stats
from .storage import RawBar

CORE_KEYS = ("divine", "chaos", "exalted")
CORE_LABELS = {"divine": "D", "chaos": "C", "exalted": "E"}

_SNAPSHOT_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE: "OrderedDict[tuple[str, str, int | None, int, str], dict[str, Any]]" = OrderedDict()
_SNAPSHOT_CACHE_MAX = 4


def clear_snapshot_cache() -> None:
    with _SNAPSHOT_CACHE_LOCK:
        _SNAPSHOT_CACHE.clear()


def _build_snapshot_from_bars(
    bars: list[RawBar],
    all_hours: list[int],
    catalog: MetadataCatalog,
    rng: dict[str, Any],
    window: int = 12,
) -> dict[str, Any]:
    rates_info = resolve_core_rates_e(bars, catalog)
    core_ids = rates_info["ids"]
    core_id_set = set(core_ids.values())
    window_hours = all_hours[-window:] if len(all_hours) >= window else all_hours
    lookback_24 = all_hours[-24:] if len(all_hours) >= 24 else all_hours
    by_pair_12 = _build_pair_series(bars, window_hours) if window_hours else {}
    by_pair_24 = _build_pair_series(bars, lookback_24) if lookback_24 else {}

    bands_12: dict[tuple[str, str], dict[str, Any]] = {}
    for pair_key, series in by_pair_12.items():
        b = build_clean_pair_band(series, len(window_hours))
        if b is not None:
            bands_12[pair_key] = b

    dip_signals_24: list[dict[str, Any]] = []
    if len(lookback_24) >= 8:
        hourly_prices, hourly_volumes = resolve_hourly_prices(bars, core_ids["exalted"])
        for base_key in CORE_KEYS:
            base_id = core_ids[base_key]
            for (item_id, quote_id), series in by_pair_24.items():
                if quote_id != base_id or item_id in core_id_set:
                    continue
                traded = [h for h in series if h.traded and h.p_vwap]
                active_ratio = len(traded) / max(1, len(lookback_24))
                if active_ratio < 0.75 or len(traded) < 8:
                    continue
                bid_support = sum(1 for h in traded if h.high_stock_quote > 0) / len(traded)
                if bid_support < 0.60:
                    continue
                stats = rolling_item_stats(hourly_prices, hourly_volumes, item_id, lookback_24)
                z = stats["z_score"]
                if z is None or z > -1.3:
                    continue
                p_now = float(traded[-1].p_vwap)
                med_24 = statistics.median(float(h.p_vwap) for h in traded)
                if p_now <= 0 or med_24 <= p_now * 1.08:
                    continue
                dip_signals_24.append(
                    {
                        "base_key": base_key,
                        "base_id": base_id,
                        "item_id": item_id,
                        "active_ratio": active_ratio,
                        "bid_support": bid_support,
                        "z_score": float(z),
                        "p_now": p_now,
                        "med_24": float(med_24),
                        "hourly_rate_x": sum(h.vol_target for h in traded) / len(lookback_24),
                        "drift_6h": float(stats.get("drift_6h") or 0.0),
                    }
                )

    return {
        "range": rng,
        "all_hours": all_hours,
        "window_hours": window_hours,
        "rates_info": rates_info,
        "bands_12": bands_12,
        "dip_signals_24": dip_signals_24,
    }


def get_market_snapshot(
    conn,
    db_key: str,
    league: str,
    catalog: MetadataCatalog,
    window: int = 12,
) -> dict[str, Any]:
    """Return cached precomputed hourly bands & dip signals keyed by (db, league, max_hour, hours_count)."""
    rng = storage.synced_hours_range(conn, league)
    cache_key = (str(db_key), str(league), rng.get("max_hour_ts"), int(rng.get("hours_count") or 0), str(catalog.patch))
    with _SNAPSHOT_CACHE_LOCK:
        hit = _SNAPSHOT_CACHE.get(cache_key)
        if hit is not None:
            _SNAPSHOT_CACHE.move_to_end(cache_key)
            return hit

    all_hours = storage.list_league_hours(conn, league)
    load_hours = all_hours[-max(12, 24):] if all_hours else []
    core_ids = [
        catalog.resolve_base_id("exalted"),
        catalog.resolve_base_id("chaos"),
        catalog.resolve_base_id("divine"),
    ]
    bars = (
        storage.load_core_league_bars(conn, league, core_ids, start_ts=load_hours[0], end_ts=load_hours[-1])
        if load_hours
        else []
    )
    snap = _build_snapshot_from_bars(bars, all_hours, catalog, rng, window=window)
    with _SNAPSHOT_CACHE_LOCK:
        _SNAPSHOT_CACHE[cache_key] = snap
        _SNAPSHOT_CACHE.move_to_end(cache_key)
        while len(_SNAPSHOT_CACHE) > _SNAPSHOT_CACHE_MAX:
            _SNAPSHOT_CACHE.popitem(last=False)
    return snap


def _clip(lo: float, hi: float, val: float) -> float:
    return max(lo, min(hi, val))


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = _clip(0.0, 1.0, q) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    w = pos - lo
    return sorted_vals[lo] * (1.0 - w) + sorted_vals[hi] * w


def _build_pair_series(bars: list[RawBar], window_hours: list[int]) -> dict[tuple[str, str], list[OrientedBar]]:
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


def _short_symbol(catalog: MetadataCatalog, item_id: str) -> str:
    key = catalog.base_key_for(item_id)
    if key in CORE_LABELS:
        return CORE_LABELS[key]
    return catalog.get(item_id).name_sc


def _fmt_rate(val: float) -> str:
    if val >= 100:
        return f"{val:.1f}"
    if val >= 10:
        return f"{val:.2f}"
    if val >= 1:
        return f"{val:.3f}"
    return f"{val:.4f}"


def resolve_core_rates_e(bars: list[RawBar], catalog: MetadataCatalog) -> dict[str, Any]:
    """Resolve latest E-denominated rates for D, C, E and direct pair ratios."""
    ex_id = catalog.resolve_base_id("exalted")
    div_id = catalog.resolve_base_id("divine")
    chaos_id = catalog.resolve_base_id("chaos")
    hourly_prices, _ = resolve_hourly_prices(bars, ex_id)

    rates_by_id: dict[str, float] = {ex_id: 1.0}
    sorted_hours = sorted(hourly_prices.keys())
    for cid in (chaos_id, div_id):
        val = None
        for ts in reversed(sorted_hours):
            cand = hourly_prices[ts].get(cid)
            if cand and cand > 0:
                val = float(cand)
                break
        rates_by_id[cid] = val if val is not None else (15.0 if cid == chaos_id else 250.0)

    # Also copy latest resolved prices for all items in case holding valuation needs them.
    item_prices_e: dict[str, float] = dict(rates_by_id)
    for ts in reversed(sorted_hours):
        for iid, px in hourly_prices[ts].items():
            if iid not in item_prices_e and px and px > 0:
                item_prices_e[iid] = float(px)

    rates_key = {
        "exalted": 1.0,
        "chaos": round(rates_by_id[chaos_id], 4),
        "divine": round(rates_by_id[div_id], 4),
    }
    return {
        "by_id": rates_by_id,
        "by_key": rates_key,
        "item_prices_e": item_prices_e,
        "latest_hour_ts": sorted_hours[-1] if sorted_hours else None,
        "ids": {"exalted": ex_id, "chaos": chaos_id, "divine": div_id},
    }


def _estimate_unit_gold_fee(catalog: MetadataCatalog, item_id: str, unit_price_e: float) -> tuple[int, bool]:
    meta = catalog.get(item_id)
    if meta.fee_known and meta.gold_fee > 0:
        return int(meta.gold_fee), True
    # Fallback tier estimate when item is missing from unpacked CurrencyExchange table.
    if unit_price_e >= 200:
        return 900, False
    if unit_price_e >= 40:
        return 500, False
    if unit_price_e >= 10:
        return 250, False
    return 120, False


def compute_gold_metrics(
    catalog: MetadataCatalog,
    recv_item_id: str,
    recv_qty_min: int,
    recv_qty_max: int,
    turnover_e: float,
    unit_price_e: float = 1.0,
) -> dict[str, Any]:
    """Compute expected gold fee interval & normalized gold consumption weight (0=lightest, 100=heaviest)."""
    unit_fee, exact = _estimate_unit_gold_fee(catalog, recv_item_id, unit_price_e)
    g_min = max(0, int(round(unit_fee * max(1, recv_qty_min))))
    g_max = max(g_min, int(round(unit_fee * max(1, recv_qty_max))))
    g_mid = 0.5 * (g_min + g_max)
    # Normalize gold intensity by both gold per 100E turnover and raw received stack size.
    gold_per_100e = g_mid / max(1.0, turnover_e / 100.0)
    intensity_score = _clip(0.0, 100.0, 100.0 * math.log1p(gold_per_100e / 250.0) / math.log1p(40.0))
    qty_mid = 0.5 * (max(1, recv_qty_min) + max(1, recv_qty_max))
    qty_score = _clip(0.0, 100.0, 100.0 * math.log1p(qty_mid / 5.0) / math.log1p(100.0))
    weight = round(0.65 * intensity_score + 0.35 * qty_score, 1)
    if weight <= 36.0:
        level = "省金"
    elif weight <= 64.0:
        level = "适中"
    else:
        level = "费金"
    return {
        "unit_fee": unit_fee,
        "fee_exact": exact,
        "gold_min": g_min,
        "gold_max": g_max,
        "gold_weight": weight,
        "gold_level": level,
    }


def _clean_bar_extremes(bar: OrientedBar, vwap_cv: float) -> tuple[float, float]:
    """Filter out 1:1 fat-finger fills and extreme single-bar spikes from GGG hourly extremes."""
    p_vwap = float(bar.p_vwap or 0.0)
    if p_vwap <= 0:
        return 0.0, 0.0

    raw_lo = float(bar.p_min) if bar.p_min and bar.p_min > 0 else p_vwap
    raw_hi = float(bar.p_max) if bar.p_max and bar.p_max > 0 else p_vwap

    # Guard against common 1:1 typo fills when normal market ratio is well above 2.
    if p_vwap > 2.0 and raw_lo <= 1.05:
        raw_lo = p_vwap

    cap_frac = max(0.25, 2.8 * vwap_cv)
    down_frac = max(0.0, (p_vwap - raw_lo) / p_vwap)
    up_frac = max(0.0, (raw_hi - p_vwap) / p_vwap)

    # Bound single-sided asymmetry relative to opposite side's plausible deviation.
    clean_up = up_frac if up_frac <= cap_frac else 0.0
    clean_down = down_frac if down_frac <= cap_frac else 0.0

    # If one side is completely clean and the other side is grossly asymmetric, reject the outlier side.
    if clean_down > 0 and clean_up > 0:
        down_limit = max(cap_frac * 0.65, 2.2 * clean_up)
        up_limit = max(cap_frac * 0.65, 2.2 * clean_down)
        if clean_down > down_limit:
            clean_down = 0.0
        if clean_up > up_limit:
            clean_up = 0.0
    elif clean_down > 0 and raw_hi > p_vwap:
        # Opposite side spiked away; keep down only if modest.
        if clean_down > min(0.18, cap_frac * 0.7):
            clean_down = 0.0
    elif clean_up > 0 and raw_lo < p_vwap:
        if clean_up > min(0.18, cap_frac * 0.7):
            clean_up = 0.0

    return p_vwap * (1.0 - clean_down), p_vwap * (1.0 + clean_up)


def build_clean_pair_band(active: list[OrientedBar], window_len: int) -> dict[str, Any] | None:
    """Build realistic executable buy/sell price intervals from hourly bars after typo filtering."""
    traded = [h for h in active if h.traded and h.p_vwap and h.p_vwap > 0]
    if len(traded) < max(3, min(4, window_len // 2)):
        return None

    vwaps = [float(h.p_vwap) for h in traded]
    sorted_vwaps = sorted(vwaps)
    mean_v = statistics.mean(vwaps)
    std_v = statistics.pstdev(vwaps) if len(vwaps) > 1 else 0.0
    vwap_cv = std_v / mean_v if mean_v > 0 else 0.0

    p20 = _quantile(sorted_vwaps, 0.20)
    p50 = _quantile(sorted_vwaps, 0.50)
    p80 = _quantile(sorted_vwaps, 0.80)

    clean_down_fracs: list[float] = []
    clean_up_fracs: list[float] = []
    for h in traded:
        pv = float(h.p_vwap)
        c_lo, c_hi = _clean_bar_extremes(h, vwap_cv)
        if c_lo < pv:
            clean_down_fracs.append((pv - c_lo) / pv)
        if c_hi > pv:
            clean_up_fracs.append((c_hi - pv) / pv)

    # Extra defense against skewed 1:1/fat-finger pollution across the whole window.
    cap_frac = min(0.28, max(0.18, 2.5 * vwap_cv))
    med_down = min(cap_frac, statistics.median(clean_down_fracs)) if clean_down_fracs else 0.0
    med_up = min(cap_frac, statistics.median(clean_up_fracs)) if clean_up_fracs else 0.0

    recent = traded[-3:]
    sum_t = sum(h.vol_target for h in recent)
    sum_q = sum(h.vol_quote for h in recent)
    vwap_3h = (sum_q / sum_t) if sum_t > 0 else vwaps[-1]
    p_ref = 0.65 * vwaps[-1] + 0.35 * vwap_3h

    # Anchor buy/sell bands jointly to the rolling VWAP quantiles and filtered intrahour spread.
    if med_down > 0:
        band_buy_lo = min(p20, p_ref * (1.0 - 0.65 * med_down))
        band_buy_hi = min(p_ref * 0.995, max(p20, p_ref * (1.0 - 0.28 * med_down)))
    else:
        band_buy_lo = min(p20, p_ref * 0.95)
        band_buy_hi = min(p_ref * 0.995, max(p20, p50))
    if band_buy_lo <= 0:
        band_buy_lo = p_ref * 0.92
    if band_buy_hi < band_buy_lo:
        band_buy_hi = band_buy_lo

    if med_up > 0:
        band_sell_lo = max(p_ref * 1.005, min(p80, p_ref * (1.0 + 0.28 * med_up)))
        band_sell_hi = max(p80, p_ref * (1.0 + 0.65 * med_up))
    else:
        band_sell_lo = max(p_ref * 1.005, min(p80, max(p50, p_ref * 1.01)))
        band_sell_hi = max(p80, p_ref * 1.05)
    if band_sell_hi < band_sell_lo:
        band_sell_hi = band_sell_lo

    # Keep buy/sell strictly separated from fat-finger hallucinations.
    band_buy_lo = max(band_buy_lo, p_ref * (1.0 - cap_frac))
    band_sell_hi = min(band_sell_hi, p_ref * (1.0 + cap_frac))
    if band_buy_lo > band_buy_hi:
        band_buy_lo = band_buy_hi * 0.98
    if band_sell_hi < band_sell_lo:
        band_sell_hi = band_sell_lo * 1.02

    active_ratio = len(traded) / max(1, window_len)
    bid_support_ratio = sum(1 for h in traded if h.high_stock_quote > 0) / len(traded)
    two_sided_ratio = sum(
        1 for h in traded if h.high_stock_target > 0 and h.high_stock_quote > 0
    ) / len(traded)
    hourly_rate_x = sum(h.vol_target for h in traded) / max(1, window_len)

    mid = max(1, len(traded) // 2)
    early = traded[:mid]
    late = traded[mid:]
    et = sum(h.vol_target for h in early)
    lt = sum(h.vol_target for h in late)
    vwap_early = sum(h.vol_quote for h in early) / et if et > 0 else vwaps[0]
    vwap_late = sum(h.vol_quote for h in late) / lt if lt > 0 else vwaps[-1]
    trend_pct = (vwap_late - vwap_early) / vwap_early if vwap_early > 0 else 0.0

    return {
        "last_trade_hour": traded[-1].hour_ts,
        "p_last": vwaps[-1],
        "p_ref": p_ref,
        "p20": p20,
        "p50": p50,
        "p80": p80,
        "buy_lo": band_buy_lo,
        "buy_hi": band_buy_hi,
        "sell_lo": band_sell_lo,
        "sell_hi": band_sell_hi,
        "med_down_pct": med_down * 100.0,
        "med_up_pct": med_up * 100.0,
        "vwap_cv": vwap_cv,
        "trend_pct": trend_pct * 100.0,
        "active_hours": len(traded),
        "window_hours": window_len,
        "active_ratio": active_ratio,
        "bid_support_ratio": bid_support_ratio,
        "two_sided_ratio": two_sided_ratio,
        "hourly_rate_x": hourly_rate_x,
        "latest_stock_item": traded[-1].high_stock_target,
        "latest_stock_base": traded[-1].high_stock_quote,
    }


def _budget_for_currency(avail_wallet: dict[str, int], key: str) -> int:
    return max(0, int(avail_wallet.get(key, 0)))


SINGLE_ORDER_SOFT_CAP_E = 6000.0
SINGLE_ORDER_GOLD_SOFT_CAP = 120000
MAX_ACTIVE_ORDERS = 5
MAX_PENDING_ACTIONS = 3
ORDER_CANCEL_COOLDOWN_SECONDS = 2700  # 45 minutes


MIN_PROFIT_E = 100


def evaluate_round_recommendations(
    bars: list[RawBar],
    all_hours: list[int],
    catalog: MetadataCatalog,
    avail_wallet: dict[str, int],
    active_orders: list[dict[str, Any]],
    rates_info: dict[str, Any] | None = None,
    max_items: int = 5,
    window: int = 12,
    snapshot: dict[str, Any] | None = None,
    closed_orders: list[dict[str, Any]] | None = None,
    now_ts: int | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Evaluate 0..max_items recommendations aware of open orders, pending actions, and cancel cooldowns."""
    open_count = sum(1 for o in active_orders if o.get("status") in ("placed", "holding"))
    if open_count >= MAX_ACTIVE_ORDERS:
        return [], "slots_full"

    pending_actions = sum(
        1
        for o in active_orders
        if o.get("status") == "holding" or o.get("advice_code") in ("cancel_stale", "cancel_drifted")
    )
    if pending_actions >= MAX_PENDING_ACTIONS:
        return [], "action_pending"

    remaining_slots = max(1, min(int(max_items), MAX_ACTIVE_ORDERS - open_count))
    recs = recommend_for_round(
        bars=bars,
        all_hours=all_hours,
        catalog=catalog,
        avail_wallet=avail_wallet,
        active_orders=active_orders,
        rates_info=rates_info,
        max_items=remaining_slots,
        window=window,
        snapshot=snapshot,
        closed_orders=closed_orders,
        now_ts=now_ts,
    )
    return recs, ("none" if recs else "no_opportunity")


def _choose_pay_qty(
    avail: int,
    unit_price_in_q: float,
    hourly_rate_x: float,
    base_e: float = 1.0,
) -> int:
    """Pick a safe integer amount of base currency to deploy without over-concentrating or crowding."""
    if avail < 1 or unit_price_in_q <= 0:
        return 0
    # Use up to 40% of wallet per order so the user can place multiple suggestions,
    # relaxing to 100% when wallet holds very few units (e.g., 1-2 Divine).
    wallet_cap = avail if avail <= 3 else max(1, int(math.floor(avail * 0.40)))
    vol_cap_q = max(1, int(math.floor(hourly_rate_x * 0.12 * unit_price_in_q)))
    # Soft cap per single passive order (~6,000 E) so huge stashes don't get 350 D mega-orders.
    e_cap_q = max(1, int(math.floor(SINGLE_ORDER_SOFT_CAP_E / max(1e-9, base_e))))
    pay_qty = min(wallet_cap, vol_cap_q, e_cap_q)
    # Require enough pay_qty to receive at least 1 unit at conservative buy_hi.
    if pay_qty < unit_price_in_q:
        if avail >= unit_price_in_q and unit_price_in_q <= vol_cap_q:
            pay_qty = int(math.ceil(unit_price_in_q))
        else:
            return 0
    return max(0, min(avail, pay_qty))


def recommend_for_round(
    bars: list[RawBar],
    all_hours: list[int],
    catalog: MetadataCatalog,
    avail_wallet: dict[str, int],
    active_orders: list[dict[str, Any]],
    rates_info: dict[str, Any] | None = None,
    max_items: int = 5,
    window: int = 12,
    snapshot: dict[str, Any] | None = None,
    closed_orders: list[dict[str, Any]] | None = None,
    now_ts: int | None = None,
) -> list[dict[str, Any]]:
    """Generate 0..max_items interval trading recommendations tailored to current wallet and open orders."""
    total_units = sum(max(0, int(avail_wallet.get(k, 0))) for k in CORE_KEYS)
    if total_units <= 0:
        return []

    if snapshot is None:
        if not all_hours or not bars:
            return []
        snapshot = _build_snapshot_from_bars(bars, all_hours, catalog, {}, window=window)

    all_hours = snapshot["all_hours"]
    window_hours = snapshot["window_hours"]
    if not all_hours or not window_hours:
        return []

    rates_info = rates_info or snapshot["rates_info"]
    rates_by_id = rates_info["by_id"]
    core_ids = rates_info["ids"]
    core_id_set = set(core_ids.values())
    bands_12: dict[tuple[str, str], dict[str, Any]] = snapshot["bands_12"]
    dip_signals_24: list[dict[str, Any]] = snapshot["dip_signals_24"]

    ts_now = int(now_ts if now_ts is not None else time.time())
    # Exclude items that already have an open/holding order in this round,
    # and track active leg-1 exposure per currency key so recommendations favor idle currencies.
    busy_items: set[str] = set()
    active_by_key: dict[str, int] = {k: 0 for k in CORE_KEYS}
    for o in active_orders:
        if o.get("status") in ("placed", "holding"):
            if o.get("recv_currency_id") not in core_id_set:
                busy_items.add(o["recv_currency_id"])
            if o.get("pay_currency_id") not in core_id_set:
                busy_items.add(o["pay_currency_id"])
            if int(o.get("leg", 1)) == 1:
                pk = catalog.base_key_for(o.get("pay_currency_id") or "")
                if pk in active_by_key:
                    active_by_key[pk] += 1

    # Cooldown: avoid re-recommending an item the user just cancelled within ORDER_CANCEL_COOLDOWN_SECONDS.
    if closed_orders:
        for o in closed_orders:
            if o.get("status") != "cancelled":
                continue
            closed_ts = int(o.get("closed_at") or o.get("updated_at") or 0)
            if closed_ts > 0 and (ts_now - closed_ts) <= ORDER_CANCEL_COOLDOWN_SECONDS:
                if o.get("recv_currency_id") not in core_id_set:
                    busy_items.add(o["recv_currency_id"])
                if o.get("pay_currency_id") not in core_id_set:
                    busy_items.add(o["pay_currency_id"])

    candidates: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Strategy 1: Interval Flip (buy low band, sell high band in same quote)
    # ------------------------------------------------------------------
    for base_key in CORE_KEYS:
        avail = _budget_for_currency(avail_wallet, base_key)
        if avail < 1:
            continue
        base_id = core_ids[base_key]
        base_sym = CORE_LABELS[base_key]
        base_e = float(rates_by_id[base_id])

        for (item_id, quote_id), band in bands_12.items():
            if quote_id != base_id or item_id in core_id_set or item_id in busy_items:
                continue
            if band["active_ratio"] < 0.65 or band["bid_support_ratio"] < 0.55:
                continue
            if band["trend_pct"] < -10.0:
                continue

            item_price_e = band["p_ref"] * base_e
            if item_price_e < 1.0:
                continue

            pay_qty = _choose_pay_qty(avail, band["buy_hi"], band["hourly_rate_x"], base_e=base_e)
            if pay_qty < 1:
                continue
            recv_min = int(math.floor(pay_qty / band["buy_hi"]))
            recv_max = int(math.floor(pay_qty / band["buy_lo"]))
            if recv_min < 1:
                continue
            recv_max = max(recv_min, recv_max)
            actual_pay_hi = int(math.ceil(recv_min * band["buy_hi"]))
            if actual_pay_hi < pay_qty and actual_pay_hi >= 1:
                pay_qty = actual_pay_hi
                recv_max = max(recv_min, int(math.floor(pay_qty / band["buy_lo"])))

            sell_recv_min = int(math.floor(recv_min * band["sell_lo"]))
            sell_recv_max = int(math.floor(recv_max * band["sell_hi"]))
            cost_e = pay_qty * base_e
            profit_e_min = (sell_recv_min - pay_qty) * base_e
            profit_e_max = (sell_recv_max - pay_qty) * base_e
            mid_profit_e = 0.5 * (profit_e_min + profit_e_max)

            if not profit_e_min >= MIN_PROFIT_E:
                continue

            # Gold across both legs (leg 1 buy target item, leg 2 sell back to base currency).
            g1 = compute_gold_metrics(catalog, item_id, recv_min, recv_max, cost_e, item_price_e)
            g2 = compute_gold_metrics(
                catalog,
                base_id,
                max(1, sell_recv_min),
                max(1, sell_recv_max),
                max(1.0, sell_recv_max * base_e),
                base_e,
            )
            gold_min = g1["gold_min"] + g2["gold_min"]
            gold_max = g1["gold_max"] + g2["gold_max"]
            if gold_max > SINGLE_ORDER_GOLD_SOFT_CAP and recv_min > 1:
                continue
            gold_weight = round(0.55 * g1["gold_weight"] + 0.45 * g2["gold_weight"], 1)
            gold_level = "省金" if gold_weight <= 36 else ("适中" if gold_weight <= 64 else "费金")

            est_wait_min = round(
                _clip(12.0, 240.0, 60.0 * (recv_max / max(0.2, 0.12 * band["hourly_rate_x"])) * 1.4),
                0,
            )
            fill_prob = _clip(
                0.35,
                0.95,
                (0.45 * band["active_ratio"] + 0.35 * band["two_sided_ratio"] + 0.20 * (1.0 - min(1.0, band["vwap_cv"] * 2.5))),
            )
            score = (
                45.0 * math.log1p(max(0.0, mid_profit_e)) / math.log1p(120.0)
                + 25.0 * fill_prob
                + 20.0 * (1.0 - gold_weight / 100.0)
                + 10.0 * math.exp(-est_wait_min / 90.0)
            )
            meta = catalog.get(item_id)
            candidates.append(
                {
                    "id": f"flip:{base_key}:{item_id}",
                    "strategy": "interval_flip",
                    "strategy_label": "区间波段",
                    "item_id": item_id,
                    "item_name_sc": meta.name_sc,
                    "item_name_en": meta.name_en,
                    "category_sc": meta.category_sc,
                    "pay_currency_id": base_id,
                    "pay_currency_key": base_key,
                    "pay_symbol": base_sym,
                    "pay_qty": pay_qty,
                    "recv_currency_id": item_id,
                    "recv_name_sc": meta.name_sc,
                    "recv_qty_min": recv_min,
                    "recv_qty_max": recv_max,
                    "buy_price_lo": round(band["buy_lo"], 4),
                    "buy_price_hi": round(band["buy_hi"], 4),
                    "buy_ratio_text": f"1 {meta.name_sc} ≈ {_fmt_rate(band['buy_lo'])}~{_fmt_rate(band['buy_hi'])} {base_sym}",
                    "target_sell_currency_id": base_id,
                    "target_sell_symbol": base_sym,
                    "target_sell_price_lo": round(band["sell_lo"], 4),
                    "target_sell_price_hi": round(band["sell_hi"], 4),
                    "sell_ratio_text": f"1 {meta.name_sc} ≈ {_fmt_rate(band['sell_lo'])}~{_fmt_rate(band['sell_hi'])} {base_sym}",
                    "sell_recv_min": sell_recv_min,
                    "sell_recv_max": sell_recv_max,
                    "entry_cost_e": round(cost_e, 1),
                    "est_profit_e_min": round(profit_e_min, 1),
                    "est_profit_e_max": round(profit_e_max, 1),
                    "gold_min": gold_min,
                    "gold_max": gold_max,
                    "gold_weight": gold_weight,
                    "gold_level": gold_level,
                    "est_wait_minutes": est_wait_min,
                    "active_ratio": round(band["active_ratio"], 2),
                    "bid_support_ratio": round(band["bid_support_ratio"], 2),
                    "fill_prob": round(fill_prob, 2),
                    "trend_pct": round(band["trend_pct"], 1),
                    "invalidation_text": f"挂单超过 {int(max(45, est_wait_min * 1.8))} 分钟未成，或市场均价跌破 {_fmt_rate(band['buy_lo'] * 0.88)} {base_sym}",
                    "rationale_text": f"近 {band['window_hours']}h 连续活跃 {int(band['active_ratio']*100)}%，已过滤 1:1 极值毛刺；净化后区间 P20={_fmt_rate(band['p20'])} / P80={_fmt_rate(band['p80'])} {base_sym}。",
                    "score": round(score, 2),
                }
            )

    # ------------------------------------------------------------------
    # Strategy 2: Cross-currency route (buy X in Q_in, sell X in Q_out)
    # ------------------------------------------------------------------
    bands_by_item: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for (item_id, quote_id), band in bands_12.items():
        if item_id in core_id_set or item_id in busy_items or quote_id not in core_id_set:
            continue
        q_key = catalog.base_key_for(quote_id)
        if band["active_ratio"] >= 0.65 and band["bid_support_ratio"] >= 0.55 and band["trend_pct"] >= -8.0:
            bands_by_item[item_id][q_key] = band

    for item_id, qmap in bands_by_item.items():
        if len(qmap) < 2:
            continue
        for in_key, in_band in qmap.items():
            avail = _budget_for_currency(avail_wallet, in_key)
            if avail < 1:
                continue
            in_id = core_ids[in_key]
            in_e = float(rates_by_id[in_id])
            item_e = in_band["p_ref"] * in_e
            if item_e < 1.0:
                continue

            for out_key, out_band in qmap.items():
                if out_key == in_key:
                    continue
                out_id = core_ids[out_key]
                out_e = float(rates_by_id[out_id])
                # Avoid extreme bogus cross-pair gaps (>35% usually indicates stale/thin side)
                edge_mid_pct = ((out_band["p_ref"] * out_e) - (in_band["p_ref"] * in_e)) / max(1e-9, in_band["p_ref"] * in_e) * 100.0
                if edge_mid_pct < 4.5 or edge_mid_pct > 35.0:
                    continue

                # Use conservative buy_hi -> sell_lo for profit lower bound, mid/p50 for upper bound.
                buy_lo = min(in_band["p50"], in_band["p_ref"] * 0.995)
                buy_hi = in_band["p_ref"] * 1.01
                if buy_lo > buy_hi:
                    buy_lo = buy_hi * 0.98
                sell_lo = out_band["sell_lo"]
                sell_hi = max(out_band["p50"], out_band["p_ref"] * 1.015)
                if sell_hi < sell_lo:
                    sell_hi = sell_lo * 1.02

                eff_hourly = min(in_band["hourly_rate_x"], out_band["hourly_rate_x"])
                pay_qty = _choose_pay_qty(avail, buy_hi, eff_hourly, base_e=in_e)
                if pay_qty < 1:
                    continue
                recv_min = int(math.floor(pay_qty / buy_hi))
                recv_max = int(math.floor(pay_qty / buy_lo))
                if recv_min < 1:
                    continue
                recv_max = max(recv_min, recv_max)
                actual_pay_hi = int(math.ceil(recv_min * buy_hi))
                if actual_pay_hi < pay_qty and actual_pay_hi >= 1:
                    pay_qty = actual_pay_hi
                    recv_max = max(recv_min, int(math.floor(pay_qty / buy_lo)))

                sell_recv_min = int(math.floor(recv_min * sell_lo))
                sell_recv_max = int(math.floor(recv_max * sell_hi))
                if sell_recv_min < 1:
                    continue

                cost_e = pay_qty * in_e
                profit_e_min = sell_recv_min * out_e - cost_e
                profit_e_max = sell_recv_max * out_e - cost_e
                mid_profit_e = 0.5 * (profit_e_min + profit_e_max)
                if not profit_e_min >= MIN_PROFIT_E:
                    continue

                g1 = compute_gold_metrics(catalog, item_id, recv_min, recv_max, cost_e, item_e)
                g2 = compute_gold_metrics(catalog, out_id, sell_recv_min, sell_recv_max, sell_recv_max * out_e, out_e)
                gold_min = g1["gold_min"] + g2["gold_min"]
                gold_max = g1["gold_max"] + g2["gold_max"]
                if gold_max > SINGLE_ORDER_GOLD_SOFT_CAP and recv_min > 1:
                    continue
                gold_weight = round(0.55 * g1["gold_weight"] + 0.45 * g2["gold_weight"], 1)
                gold_level = "省金" if gold_weight <= 36 else ("适中" if gold_weight <= 64 else "费金")

                est_wait_min = round(_clip(15.0, 200.0, 60.0 * (recv_max / max(0.2, 0.12 * eff_hourly)) * 1.5), 0)
                min_act = min(in_band["active_ratio"], out_band["active_ratio"])
                fill_prob = _clip(0.35, 0.92, min_act * 0.9)
                score = (
                    45.0 * math.log1p(max(0.0, mid_profit_e)) / math.log1p(120.0)
                    + 22.0 * fill_prob
                    + 23.0 * (1.0 - gold_weight / 100.0)
                    + 10.0 * math.exp(-est_wait_min / 90.0)
                )
                meta = catalog.get(item_id)
                in_sym = CORE_LABELS[in_key]
                out_sym = CORE_LABELS[out_key]
                candidates.append(
                    {
                        "id": f"cross:{in_key}:{out_key}:{item_id}",
                        "strategy": "cross_route",
                        "strategy_label": f"跨币套利 {in_sym}→{out_sym}",
                        "item_id": item_id,
                        "item_name_sc": meta.name_sc,
                        "item_name_en": meta.name_en,
                        "category_sc": meta.category_sc,
                        "pay_currency_id": in_id,
                        "pay_currency_key": in_key,
                        "pay_symbol": in_sym,
                        "pay_qty": pay_qty,
                        "recv_currency_id": item_id,
                        "recv_name_sc": meta.name_sc,
                        "recv_qty_min": recv_min,
                        "recv_qty_max": recv_max,
                        "buy_price_lo": round(buy_lo, 4),
                        "buy_price_hi": round(buy_hi, 4),
                        "buy_ratio_text": f"1 {meta.name_sc} ≈ {_fmt_rate(buy_lo)}~{_fmt_rate(buy_hi)} {in_sym}",
                        "target_sell_currency_id": out_id,
                        "target_sell_symbol": out_sym,
                        "target_sell_price_lo": round(sell_lo, 4),
                        "target_sell_price_hi": round(sell_hi, 4),
                        "sell_ratio_text": f"1 {meta.name_sc} ≈ {_fmt_rate(sell_lo)}~{_fmt_rate(sell_hi)} {out_sym}",
                        "sell_recv_min": sell_recv_min,
                        "sell_recv_max": sell_recv_max,
                        "entry_cost_e": round(cost_e, 1),
                        "est_profit_e_min": round(profit_e_min, 1),
                        "est_profit_e_max": round(profit_e_max, 1),
                        "gold_min": gold_min,
                        "gold_max": gold_max,
                        "gold_weight": gold_weight,
                        "gold_level": gold_level,
                        "est_wait_minutes": est_wait_min,
                        "active_ratio": round(min_act, 2),
                        "bid_support_ratio": round(min(in_band["bid_support_ratio"], out_band["bid_support_ratio"]), 2),
                        "fill_prob": round(fill_prob, 2),
                        "trend_pct": round(in_band["trend_pct"], 1),
                        "invalidation_text": f"挂单超过 {int(max(45, est_wait_min * 1.8))} 分钟未成，或 {in_sym}/{out_sym} 跨盘折算差价收窄至 3% 以下",
                        "rationale_text": f"{in_sym} 盘口折合 {in_band['p_ref']*in_e:.1f}E，{out_sym} 盘口折合 {out_band['p_ref']*out_e:.1f}E，跨币价差约 {edge_mid_pct:.1f}%；走 {out_sym} 出口{'更省金币' if out_key in ('divine', 'chaos') else '变现快'}。",
                        "score": round(score, 2),
                    }
                )

    # ------------------------------------------------------------------
    # Strategy 3: Mean-reversion dip hold (24h liquid & Z <= -1.3)
    # ------------------------------------------------------------------
    for sig in dip_signals_24:
        base_key = sig["base_key"]
        avail = _budget_for_currency(avail_wallet, base_key)
        if avail < 1:
            continue
        item_id = sig["item_id"]
        if item_id in busy_items:
            continue
        base_id = sig["base_id"]
        base_sym = CORE_LABELS[base_key]
        base_e = float(rates_by_id[base_id])
        p_now = sig["p_now"]
        med_24 = sig["med_24"]
        if p_now * base_e < 1.0:
            continue
        active_ratio = sig["active_ratio"]
        bid_support = sig["bid_support"]
        z = sig["z_score"]
        hourly_rate_x = sig["hourly_rate_x"]

        buy_lo = p_now * 0.97
        buy_hi = p_now * 1.01
        direct = bands_12.get((item_id, base_id))
        if not direct or direct["active_ratio"] < .65 or direct["bid_support_ratio"] < .55 or direct["trend_pct"] < -10:
            continue
        sell_lo = direct["sell_lo"]
        sell_hi = max(sell_lo, med_24 * 0.99)

        pay_qty = _choose_pay_qty(avail, buy_hi, hourly_rate_x, base_e=base_e)
        if pay_qty < 1:
            continue
        recv_min = int(math.floor(pay_qty / buy_hi))
        recv_max = int(math.floor(pay_qty / buy_lo))
        if recv_min < 1:
            continue
        recv_max = max(recv_min, recv_max)
        actual_pay_hi = int(math.ceil(recv_min * buy_hi))
        if actual_pay_hi < pay_qty and actual_pay_hi >= 1:
            pay_qty = actual_pay_hi
            recv_max = max(recv_min, int(math.floor(pay_qty / buy_lo)))
        sell_recv_min = int(math.floor(recv_min * sell_lo))
        sell_recv_max = int(math.floor(recv_max * sell_hi))
        cost_e = pay_qty * base_e
        profit_e_min = (sell_recv_min - pay_qty) * base_e
        profit_e_max = (sell_recv_max - pay_qty) * base_e
        mid_profit_e = 0.5 * (profit_e_min + profit_e_max)
        if not profit_e_min >= MIN_PROFIT_E:
            continue

        g1 = compute_gold_metrics(catalog, item_id, recv_min, recv_max, cost_e, p_now * base_e)
        g2 = compute_gold_metrics(catalog, base_id, max(1, sell_recv_min), max(1, sell_recv_max), max(1.0, sell_recv_max * base_e), base_e)
        if (g1["gold_max"] + g2["gold_max"]) > SINGLE_ORDER_GOLD_SOFT_CAP and recv_min > 1:
            continue
        gold_weight = round(0.55 * g1["gold_weight"] + 0.45 * g2["gold_weight"], 1)
        gold_level = "省金" if gold_weight <= 36 else ("适中" if gold_weight <= 64 else "费金")
        est_wait_min = 120.0
        score = (
            42.0 * math.log1p(max(0.0, mid_profit_e)) / math.log1p(120.0)
            + 22.0 * active_ratio
            + 20.0 * (1.0 - gold_weight / 100.0)
            + 6.0
        )
        meta = catalog.get(item_id)
        discount_pct = (med_24 - p_now) / med_24 * 100.0
        candidates.append(
            {
                "id": f"dip:{base_key}:{item_id}",
                "strategy": "dip_hold",
                "strategy_label": "超跌低吸",
                "item_id": item_id,
                "item_name_sc": meta.name_sc,
                "item_name_en": meta.name_en,
                "category_sc": meta.category_sc,
                "pay_currency_id": base_id,
                "pay_currency_key": base_key,
                "pay_symbol": base_sym,
                "pay_qty": pay_qty,
                "recv_currency_id": item_id,
                "recv_name_sc": meta.name_sc,
                "recv_qty_min": recv_min,
                "recv_qty_max": recv_max,
                "buy_price_lo": round(buy_lo, 4),
                "buy_price_hi": round(buy_hi, 4),
                "buy_ratio_text": f"1 {meta.name_sc} ≈ {_fmt_rate(buy_lo)}~{_fmt_rate(buy_hi)} {base_sym}",
                "target_sell_currency_id": base_id,
                "target_sell_symbol": base_sym,
                "target_sell_price_lo": round(sell_lo, 4),
                "target_sell_price_hi": round(sell_hi, 4),
                "sell_ratio_text": f"1 {meta.name_sc} ≈ {_fmt_rate(sell_lo)}~{_fmt_rate(sell_hi)} {base_sym}",
                "sell_recv_min": sell_recv_min,
                "sell_recv_max": sell_recv_max,
                "entry_cost_e": round(cost_e, 1),
                "est_profit_e_min": round(profit_e_min, 1),
                "est_profit_e_max": round(profit_e_max, 1),
                "gold_min": g1["gold_min"] + g2["gold_min"],
                "gold_max": g1["gold_max"] + g2["gold_max"],
                "gold_weight": gold_weight,
                "gold_level": gold_level,
                "est_wait_minutes": est_wait_min,
                "active_ratio": round(active_ratio, 2),
                "bid_support_ratio": round(bid_support, 2),
                "fill_prob": round(_clip(0.4, 0.85, active_ratio * 0.8), 2),
                "trend_pct": round(sig["drift_6h"] * 100.0, 1),
                "invalidation_text": f"挂单超过 {int(est_wait_min * 1.8)} 分钟未成，或继续破位下跌超过 15%",
                "rationale_text": f"24h 活跃率 {int(active_ratio*100)}%，较中位折价 {discount_pct:.1f}%（Z={z:.2f}）。",
                "score": round(score, 2),
            }
        )

    # Sort all candidates, then reserve up to 1 best pick per available currency key
    # prioritizing currencies with fewer active leg-1 orders before filling remaining slots.
    limit = max(1, int(max_items))
    candidates.sort(key=lambda x: (-x["est_profit_e_min"], -x["score"], x["gold_weight"], x["est_wait_minutes"]))
    picked: list[dict[str, Any]] = []
    seen_items: set[str] = set()

    ordered_keys = sorted(CORE_KEYS, key=lambda k: (active_by_key.get(k, 0), CORE_KEYS.index(k)))
    for key in ordered_keys:
        if len(picked) >= limit:
            break
        if _budget_for_currency(avail_wallet, key) < 1:
            continue
        for c in candidates:
            if c["pay_currency_key"] == key and c["item_id"] not in seen_items:
                seen_items.add(c["item_id"])
                picked.append(c)
                break

    for c in candidates:
        if len(picked) >= limit:
            break
        if c["item_id"] in seen_items:
            continue
        seen_items.add(c["item_id"])
        picked.append(c)

    picked.sort(key=lambda x: (-x["est_profit_e_min"], -x["score"], x["gold_weight"], x["est_wait_minutes"]))
    return picked


def diagnose_and_refresh_orders(
    orders: list[dict[str, Any]],
    bars: list[RawBar],
    all_hours: list[int],
    catalog: MetadataCatalog,
    rates_info: dict[str, Any],
    now_ts: int | None = None,
    bands_12: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Enrich round orders with live market diagnostics, sell-band suggestions, and cancel alerts."""
    ts_now = int(now_ts if now_ts is not None else time.time())
    rates_by_id = rates_info["by_id"]
    core_ids = rates_info["ids"]
    if bands_12 is None:
        window_hours = all_hours[-12:] if len(all_hours) >= 12 else all_hours
        by_pair = _build_pair_series(bars, window_hours) if window_hours else {}
        band_lookup: dict[tuple[str, str], dict[str, Any]] = {}
        for pk, s in by_pair.items():
            b = build_clean_pair_band(s, len(window_hours))
            if b is not None:
                band_lookup[pk] = b
    else:
        band_lookup = bands_12

    out: list[dict[str, Any]] = []
    for o in orders:
        d = dict(o)
        pay_id = d["pay_currency_id"]
        recv_id = d["recv_currency_id"]
        d["pay_name_sc"] = catalog.get(pay_id).name_sc
        d["pay_symbol"] = _short_symbol(catalog, pay_id)
        d["recv_name_sc"] = catalog.get(recv_id).name_sc
        d["recv_symbol"] = _short_symbol(catalog, recv_id)
        sell_cid = d.get("target_sell_currency_id")
        if sell_cid:
            d["target_sell_symbol"] = _short_symbol(catalog, sell_cid)
        else:
            d["target_sell_symbol"] = ""

        age_min = max(0.0, (ts_now - int(d.get("updated_at") or d.get("created_at") or ts_now)) / 60.0)
        d["age_minutes"] = round(age_min, 1)

        status = d["status"]
        leg = int(d.get("leg", 1))
        advice_code = "none"
        advice_label = ""
        advice_reason = ""

        if status == "holding":
            # Compute live sell recommendation band back to target_sell_currency_id (or E fallback).
            target_q = sell_cid or core_ids["exalted"]
            q_sym = _short_symbol(catalog, target_q)
            q_e = float(rates_by_id.get(target_q, 1.0))
            band = band_lookup.get((pay_id, target_q))
            if band:
                sell_lo = band["sell_lo"]
                sell_hi = max(sell_lo * 1.02, band["sell_hi"])
            else:
                fb_e = float(rates_info["item_prices_e"].get(pay_id, 0.0))
                fb_q = fb_e / max(1e-9, q_e) if fb_e > 0 else float(d.get("target_sell_price_lo") or 0.0)
                sell_lo = max(0.0, fb_q * 0.97)
                sell_hi = max(sell_lo, fb_q * 1.03)
            qty_min = int(d["pay_qty"])
            qty_max = qty_min + int(d.get("bonus_pay_qty") or 0)
            recv_min = int(math.floor(qty_min * sell_lo))
            recv_max = int(math.floor(qty_max * sell_hi))
            cost_e = float(d.get("entry_cost_e") or 0.0)
            pnl_e_min = recv_min * q_e - cost_e
            pnl_e_max = recv_max * q_e - cost_e
            g2 = compute_gold_metrics(catalog, target_q, max(1, recv_min), max(1, recv_max), max(1.0, recv_max * q_e), q_e)

            d["live_sell_currency_id"] = target_q
            d["live_sell_symbol"] = q_sym
            d["live_sell_price_lo"] = round(sell_lo, 4)
            d["live_sell_price_hi"] = round(sell_hi, 4)
            d["live_sell_recv_min"] = max(0, recv_min)
            d["live_sell_recv_max"] = max(0, recv_max)
            d["live_pnl_e_min"] = round(pnl_e_min, 1)
            d["live_pnl_e_max"] = round(pnl_e_max, 1)
            d["live_gold_min"] = g2["gold_min"]
            d["live_gold_max"] = g2["gold_max"]
            d["live_gold_weight"] = g2["gold_weight"]
            d["live_gold_level"] = g2["gold_level"]
            advice_code = "place_sell"
            if pnl_e_max < 0:
                advice_label = "建议挂卖单退出（预计小亏）"
                advice_reason = f"行情较买入时回落，按最新区间 { _fmt_rate(sell_lo)}~{_fmt_rate(sell_hi)} {q_sym} 挂出约可收回 {recv_min}~{recv_max} {q_sym}。"
            else:
                advice_label = "待挂卖单"
                advice_reason = f"第 1 腿已成交，建议在 { _fmt_rate(sell_lo)}~{_fmt_rate(sell_hi)} {q_sym} 区间挂卖 {qty_min} 个 {d['pay_name_sc']}。"

        elif status == "placed":
            est_wait = float(d.get("est_wait_minutes") or 30.0)
            stale_limit = max(45.0, est_wait * 1.8)
            drifted = False
            drift_msg = ""

            if leg == 1:
                band = band_lookup.get((recv_id, pay_id))
                ref_lo = d.get("ref_price_lo")
                ref_hi = d.get("ref_price_hi")
                if band and ref_hi and ref_hi > 0:
                    d["live_market_vwap"] = round(band["p_last"], 4)
                    if band["p_last"] > float(ref_hi) * 1.12:
                        drifted = True
                        drift_msg = f"市场均价（{_fmt_rate(band['p_last'])}）已高于挂单上限（{_fmt_rate(float(ref_hi))}）。"
                    elif ref_lo and band["p_last"] < float(ref_lo) * 0.85:
                        drifted = True
                        drift_msg = f"市场均价（{_fmt_rate(band['p_last'])}）已跌破区间下沿（{_fmt_rate(float(ref_lo))}）。"
            else:
                band = band_lookup.get((pay_id, recv_id))
                ref_lo = d.get("ref_price_lo")
                ref_hi = d.get("ref_price_hi")
                if band and ref_lo and ref_lo > 0:
                    d["live_market_vwap"] = round(band["p_last"], 4)
                    if band["p_last"] < float(ref_lo) * 0.88:
                        drifted = True
                        drift_msg = f"市场均价（{_fmt_rate(band['p_last'])}）已低于卖出下沿（{_fmt_rate(float(ref_lo))}）。"

            # An old pair can remain in a newly published snapshot without new trades.
            placed_at = int(d.get("updated_at") or d.get("created_at") or ts_now)
            last_hour = (band or {}).get("last_trade_hour")
            if drifted and last_hour is not None and placed_at < last_hour + 3600 <= ts_now:
                advice_code = "cancel_drifted"
                advice_label = "建议撤单关闭"
                advice_reason = drift_msg
            elif age_min >= stale_limit:
                advice_code = "cancel_stale"
                advice_label = "挂单超时，建议撤单关闭"
                advice_reason = f"已挂 {int(age_min)} 分钟（超过 {int(stale_limit)} 分钟）。"
            else:
                advice_code = "wait"
                advice_label = "等待中"
                advice_reason = f"已挂 {int(age_min)} 分钟"

        d["advice_code"] = advice_code
        d["advice_label"] = advice_label
        d["advice_reason"] = advice_reason
        out.append(d)

    return out


def summarize_round(
    round_row: dict[str, Any],
    orders: list[dict[str, Any]],
    rates_info: dict[str, Any],
    actual_wallet: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Summarize round balances, locked value, gold consumed, and estimated E PnL interval."""
    rates_key = rates_info["by_key"]
    rates_by_id = rates_info["by_id"]
    core_ids = rates_info["ids"]
    item_prices_e = rates_info["item_prices_e"]

    start_d = int(round_row.get("start_d") or 0)
    start_c = int(round_row.get("start_c") or 0)
    start_e = int(round_row.get("start_e") or 0)
    avail_d = int(round_row.get("avail_d") or 0)
    avail_c = int(round_row.get("avail_c") or 0)
    avail_e = int(round_row.get("avail_e") or 0)
    bonus_d = int(round_row.get("realized_bonus_d") or 0)
    bonus_c = int(round_row.get("realized_bonus_c") or 0)
    bonus_e = int(round_row.get("realized_bonus_e") or 0)

    def _val_e(d_amt: float, c_amt: float, e_amt: float) -> float:
        return d_amt * rates_key["divine"] + c_amt * rates_key["chaos"] + e_amt

    start_rates = round_row.get("start_rates") or {}
    s_d_rate = float(start_rates.get("divine") or rates_key["divine"])
    s_c_rate = float(start_rates.get("chaos") or rates_key["chaos"])
    # Benchmark starting wallet at current rates so pure FX drift doesn't masquerade as trade profit,
    # while also exposing the nominal start_e_at_start.
    start_value_e_now = _val_e(start_d, start_c, start_e)
    start_value_e_at_start = start_d * s_d_rate + start_c * s_c_rate + start_e

    locked_d = locked_c = locked_e = 0
    holding_e_min = 0.0
    holding_e_max = 0.0
    gold_min = 0
    gold_max = 0
    placed_count = 0
    holding_count = 0
    filled_legs = 0
    cancelled_legs = 0
    alert_count = 0

    for o in orders:
        st = o["status"]
        leg = int(o.get("leg", 1))
        pay_id = o["pay_currency_id"]
        if st in ("placed", "filled", "cancelled"):
            gold_min += int(o.get("gold_min") or 0)
            gold_max += int(o.get("gold_max") or 0)
        if st == "placed":
            placed_count += 1
            if o.get("advice_code") in ("cancel_stale", "cancel_drifted"):
                alert_count += 1
            if leg == 1:
                if pay_id == core_ids["divine"]:
                    locked_d += int(o["pay_qty"])
                elif pay_id == core_ids["chaos"]:
                    locked_c += int(o["pay_qty"])
                elif pay_id == core_ids["exalted"]:
                    locked_e += int(o["pay_qty"])
            else:
                px_e = float(item_prices_e.get(pay_id) or 0.0)
                if px_e <= 0 and o.get("recv_qty_min"):
                    q_e = float(rates_by_id.get(o["recv_currency_id"], 1.0))
                    holding_e_min += int(o["recv_qty_min"]) * q_e
                    holding_e_max += int(o["recv_qty_max"]) * q_e
                else:
                    holding_e_min += int(o["pay_qty"]) * px_e
                    holding_e_max += (int(o["pay_qty"]) + int(o.get("bonus_pay_qty") or 0)) * px_e
        elif st == "holding":
            holding_count += 1
            alert_count += 1
            if o.get("live_sell_recv_min") is not None and o.get("live_sell_currency_id"):
                q_e = float(rates_by_id.get(o["live_sell_currency_id"], 1.0))
                holding_e_min += int(o["live_sell_recv_min"]) * q_e
                holding_e_max += int(o["live_sell_recv_max"]) * q_e
            else:
                px_e = float(item_prices_e.get(pay_id) or 0.0)
                holding_e_min += int(o["pay_qty"]) * px_e
                holding_e_max += (int(o["pay_qty"]) + int(o.get("bonus_pay_qty") or 0)) * px_e
        elif st == "filled":
            filled_legs += 1
        elif st == "cancelled":
            cancelled_legs += 1

    end_d_min = avail_d + locked_d
    end_c_min = avail_c + locked_c
    end_e_min = avail_e + locked_e
    end_d_max = end_d_min + max(0, bonus_d)
    end_c_max = end_c_min + max(0, bonus_c)
    end_e_max = end_e_min + max(0, bonus_e)

    total_e_min = _val_e(end_d_min, end_c_min, end_e_min) + holding_e_min
    total_e_max = _val_e(end_d_max, end_c_max, end_e_max) + holding_e_max

    net_e_min = total_e_min - start_value_e_now
    net_e_max = total_e_max - start_value_e_now
    if net_e_max < net_e_min:
        net_e_min, net_e_max = net_e_max, net_e_min

    summary: dict[str, Any] = {
        "start_wallet": {"d": start_d, "c": start_c, "e": start_e},
        "avail_wallet": {"d": avail_d, "c": avail_c, "e": avail_e},
        "locked_wallet": {"d": locked_d, "c": locked_c, "e": locked_e},
        "est_end_wallet_min": {"d": end_d_min, "c": end_c_min, "e": end_e_min},
        "est_end_wallet_max": {"d": end_d_max, "c": end_c_max, "e": end_e_max},
        "delta_wallet_min": {"d": end_d_min - start_d, "c": end_c_min - start_c, "e": end_e_min - start_e},
        "delta_wallet_max": {"d": end_d_max - start_d, "c": end_c_max - start_c, "e": end_e_max - start_e},
        "holding_value_e_min": round(holding_e_min, 1),
        "holding_value_e_max": round(holding_e_max, 1),
        "start_value_e_now": round(start_value_e_now, 1),
        "start_value_e_at_start": round(start_value_e_at_start, 1),
        "est_total_e_min": round(total_e_min, 1),
        "est_total_e_max": round(total_e_max, 1),
        "net_profit_e_min": round(net_e_min, 1),
        "net_profit_e_max": round(net_e_max, 1),
        "gold_min": gold_min,
        "gold_max": gold_max,
        "placed_count": placed_count,
        "holding_count": holding_count,
        "filled_legs": filled_legs,
        "cancelled_legs": cancelled_legs,
        "alert_count": alert_count,
        "rates_e": rates_key,
    }

    if actual_wallet is not None:
        ad = max(0, int(actual_wallet.get("d", 0)))
        ac = max(0, int(actual_wallet.get("c", 0)))
        ae = max(0, int(actual_wallet.get("e", 0)))
        actual_total_e = _val_e(ad, ac, ae)
        summary["actual_end_wallet"] = {"d": ad, "c": ac, "e": ae}
        summary["actual_delta_wallet"] = {"d": ad - start_d, "c": ac - start_c, "e": ae - start_e}
        summary["actual_net_profit_e"] = round(actual_total_e - start_value_e_now, 1)

    return summary
