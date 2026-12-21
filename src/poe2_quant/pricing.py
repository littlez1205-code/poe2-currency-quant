"""Ratio normalization and Bridge-Currency VWAP Graph resolver."""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable

from .metadata import BASE_CURRENCIES
from .storage import RawBar


@dataclass(frozen=True)
class OrientedBar:
    hour_ts: int
    target: str
    quote: str
    vol_target: int
    vol_quote: int
    low_stock_target: int
    high_stock_target: int
    low_stock_quote: int
    high_stock_quote: int
    p_min: float | None
    p_vwap: float | None
    p_max: float | None

    @property
    def traded(self) -> bool:
        return self.vol_target > 0 and self.vol_quote > 0 and self.p_vwap is not None


def orient_bar(bar: RawBar, target: str) -> OrientedBar | None:
    """Normalize a RawBar into quote-per-target prices guaranteeing 0 < p_min <= p_vwap <= p_max."""
    if bar.item_a == target:
        quote = bar.item_b
        vol_t, vol_q = bar.vol_a, bar.vol_b
        ls_t, hs_t = bar.low_stock_a, bar.high_stock_a
        ls_q, hs_q = bar.low_stock_b, bar.high_stock_b
        lr_t, lr_q = bar.low_ratio_a, bar.low_ratio_b
        hr_t, hr_q = bar.high_ratio_a, bar.high_ratio_b
    elif bar.item_b == target:
        quote = bar.item_a
        vol_t, vol_q = bar.vol_b, bar.vol_a
        ls_t, hs_t = bar.low_stock_b, bar.high_stock_b
        ls_q, hs_q = bar.low_stock_a, bar.high_stock_a
        lr_t, lr_q = bar.low_ratio_b, bar.low_ratio_a
        hr_t, hr_q = bar.high_ratio_b, bar.high_ratio_a
    else:
        return None

    if vol_t <= 0 or vol_q <= 0:
        return OrientedBar(
            hour_ts=bar.hour_ts,
            target=target,
            quote=quote,
            vol_target=vol_t,
            vol_quote=vol_q,
            low_stock_target=ls_t,
            high_stock_target=hs_t,
            low_stock_quote=ls_q,
            high_stock_quote=hs_q,
            p_min=None,
            p_vwap=None,
            p_max=None,
        )

    p_vwap = vol_q / vol_t
    cands = [p_vwap]
    # GGG lowest_ratio/highest_ratio are ordered by item_a/item_b, so orient by taking min/max.
    if lr_t > 0 and lr_q > 0:
        cands.append(lr_q / lr_t)
    if hr_t > 0 and hr_q > 0:
        cands.append(hr_q / hr_t)
    p_min = min(cands)
    p_max = max(cands)

    return OrientedBar(
        hour_ts=bar.hour_ts,
        target=target,
        quote=quote,
        vol_target=vol_t,
        vol_quote=vol_q,
        low_stock_target=ls_t,
        high_stock_target=hs_t,
        low_stock_quote=ls_q,
        high_stock_quote=hs_q,
        p_min=p_min,
        p_vwap=p_vwap,
        p_max=p_max,
    )


def _weighted_avg(pairs: list[tuple[float, float]]) -> float | None:
    total_w = sum(w for _, w in pairs if w > 0)
    if total_w <= 0:
        return None
    return sum(v * w for v, w in pairs if w > 0) / total_w


def resolve_hourly_prices(
    bars: Iterable[RawBar],
    base_currency_id: str,
    bridge_ids: Iterable[str] | None = None,
) -> tuple[dict[int, dict[str, float]], dict[int, dict[str, float]]]:
    """Resolve item prices & base-denominated volumes per hour using a Bridge-Currency VWAP graph."""
    if bridge_ids is None:
        bridges = [cid for cid in BASE_CURRENCIES.values() if cid != base_currency_id]
    else:
        bridges = [cid for cid in bridge_ids if cid != base_currency_id]

    by_hour: dict[int, list[RawBar]] = defaultdict(list)
    for b in bars:
        by_hour[b.hour_ts].append(b)

    hourly_prices: dict[int, dict[str, float]] = {}
    hourly_volumes: dict[int, dict[str, float]] = {}
    prev_bridges: dict[str, float] = {}

    for hour_ts in sorted(by_hour.keys()):
        hbars = by_hour[hour_ts]
        prices: dict[str, float] = {base_currency_id: 1.0}
        vols_in_base: dict[str, float] = defaultdict(float)

        # Observations per target item: list of (quote_item, p_vwap_in_quote, vol_target)
        obs: dict[str, list[tuple[str, float, int]]] = defaultdict(list)
        for b in hbars:
            if b.vol_a <= 0 or b.vol_b <= 0:
                continue
            oa = orient_bar(b, b.item_a)
            ob = orient_bar(b, b.item_b)
            if oa and oa.traded:
                obs[b.item_a].append((b.item_b, float(oa.p_vwap), oa.vol_target))
            if ob and ob.traded:
                obs[b.item_b].append((b.item_a, float(ob.p_vwap), ob.vol_target))

        allowed_quotes = {base_currency_id}
        for bridge_id in bridges:
            direct = [
                (p_q, float(v_t))
                for q, p_q, v_t in obs.get(bridge_id, ())
                if q == base_currency_id and p_q > 0
            ]
            price = _weighted_avg(direct)
            if price is None:
                price = prev_bridges.get(bridge_id)
            if price is not None and price > 0:
                prices[bridge_id] = price
                prev_bridges[bridge_id] = price
                allowed_quotes.add(bridge_id)

        for item_id, item_obs in obs.items():
            if item_id in prices:
                continue
            cands = [
                (p_q * prices[q], float(v_t))
                for q, p_q, v_t in item_obs
                if q in allowed_quotes and q in prices and p_q > 0
            ]
            p = _weighted_avg(cands)
            if p is not None and p > 0:
                prices[item_id] = p

        for item_id, item_obs in obs.items():
            if item_id not in prices:
                continue
            total_v = 0.0
            for q, _, v_t in item_obs:
                if q in allowed_quotes:
                    total_v += v_t * prices[item_id]
            vols_in_base[item_id] = total_v

        hourly_prices[hour_ts] = prices
        hourly_volumes[hour_ts] = dict(vols_in_base)

    return hourly_prices, hourly_volumes


def rolling_item_stats(
    hourly_prices: dict[int, dict[str, float]],
    hourly_volumes: dict[int, dict[str, float]],
    item_id: str,
    window_hours: list[int],
) -> dict[str, float | None]:
    vals = [hourly_prices[ts][item_id] for ts in window_hours if item_id in hourly_prices.get(ts, {})]
    if not vals:
        return {
            "latest": None,
            "mean": None,
            "std": None,
            "z_score": None,
            "cv": None,
            "drift_6h": None,
            "drift_24h": None,
            "volume_base": 0.0,
            "active_ratio": 0.0,
        }
    latest = vals[-1]
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / len(vals)
    std = math.sqrt(var)
    z_score = (latest - mean) / std if std > 1e-12 else 0.0
    cv = std / mean if mean > 1e-12 else 0.0

    def _drift(back_n: int) -> float | None:
        if len(window_hours) <= back_n:
            return None
        earlier_ts = window_hours[-(back_n + 1)]
        old_p = hourly_prices.get(earlier_ts, {}).get(item_id)
        if old_p is None or old_p <= 0:
            return None
        return (latest - old_p) / old_p

    vol_sum = sum(hourly_volumes.get(ts, {}).get(item_id, 0.0) for ts in window_hours)
    return {
        "latest": latest,
        "mean": mean,
        "std": std,
        "z_score": z_score,
        "cv": cv,
        "drift_6h": _drift(6),
        "drift_24h": _drift(24),
        "volume_base": vol_sum,
        "active_ratio": len(vals) / max(1, len(window_hours)),
    }
