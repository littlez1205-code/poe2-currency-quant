"""Strict walk-forward (zero-lookahead) backtester comparing balanced scoring vs naive max-return."""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from .metadata import MetadataCatalog
from .pricing import OrientedBar, orient_bar
from .storage import RawBar
from .strategies import rank_spread_pathways


def _index_bars(bars: list[RawBar], base_currency_id: str) -> dict[tuple[int, str], OrientedBar]:
    idx: dict[tuple[int, str], OrientedBar] = {}
    for b in bars:
        if b.item_a == base_currency_id:
            ob = orient_bar(b, b.item_b)
        elif b.item_b == base_currency_id:
            ob = orient_bar(b, b.item_a)
        else:
            continue
        if ob:
            idx[(b.hour_ts, ob.target)] = ob
    return idx


def _simulate_mode(
    bars_by_hour: dict[int, list[RawBar]],
    bar_idx: dict[tuple[int, str], OrientedBar],
    hours: list[int],
    catalog: MetadataCatalog,
    base_currency_id: str,
    window: int,
    gold_budget: int,
    capital_budget: float,
    spread_capture: float,
    profile: str,
    top_k: int,
    naive: bool,
) -> dict[str, Any]:
    total_gold = 0
    forfeited_gold = 0
    total_profit = 0.0
    orders_placed = 0
    buy_fills = 0
    both_fills = 0
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    series: list[dict[str, Any]] = []

    base_meta = catalog.get(base_currency_id)

    for i in range(window - 1, len(hours) - 1):
        hist_hours = hours[i - window + 1 : i + 1]
        next_ts = hours[i + 1]
        after_ts = hours[i + 2] if i + 2 < len(hours) else None

        hist_bars: list[RawBar] = []
        for ts in hist_hours:
            hist_bars.extend(bars_by_hour.get(ts, ()))

        cands = rank_spread_pathways(
            bars=hist_bars,
            window_hours=hist_hours,
            catalog=catalog,
            base_currency_id=base_currency_id,
            gold_budget=gold_budget,
            capital_budget=capital_budget,
            spread_capture=spread_capture,
            profile=profile,
        )
        if naive:
            cands.sort(key=lambda x: (-x["raw_gold_eff"], -x["roi_pct"]))
        chosen = cands[:top_k]

        hour_profit = 0.0
        hour_gold = 0
        hour_forfeited = 0

        for c in chosen:
            lot = c["lot"]
            q_target = int(lot["qty_item"])
            p_buy = float(c["p_buy_target"])
            p_sell = float(c["p_sell_target"])
            g_item = int(c["gold_fee"])
            g_base = int(base_meta.gold_fee)

            orders_placed += 1
            # Gold to place buy order is forfeited if unfilled in PoE 2.
            g_leg1 = q_target * g_item
            total_gold += g_leg1
            hour_gold += g_leg1

            nxt = bar_idx.get((next_ts, c["item_id"]))
            if nxt is None or not nxt.traded or nxt.p_min is None or nxt.p_min > p_buy:
                forfeited_gold += g_leg1
                hour_forfeited += g_leg1
                continue

            q_fill = min(q_target, max(1, int(math.floor(0.25 * nxt.vol_target))))
            buy_fills += 1
            b_spent = max(1, int(math.ceil(q_fill * p_buy - 1e-9)))

            if nxt.p_max is not None and nxt.p_max >= p_sell:
                b_recv = int(math.floor(q_fill * p_sell + 1e-9))
                both_fills += 1
            else:
                # Liquidate unsold inventory at next available VWAP.
                liq_bar = bar_idx.get((after_ts, c["item_id"])) if after_ts is not None else None
                liq_price = (
                    float(liq_bar.p_vwap)
                    if liq_bar and liq_bar.traded and liq_bar.p_vwap is not None
                    else float(nxt.p_vwap)
                )
                b_recv = int(math.floor(q_fill * liq_price + 1e-9))

            g_leg2 = max(0, b_recv) * g_base
            total_gold += g_leg2
            hour_gold += g_leg2
            pnl = float(b_recv - b_spent)
            total_profit += pnl
            hour_profit += pnl

        equity += hour_profit
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        realized_eff = (total_profit / total_gold * 10000.0) if total_gold > 0 else 0.0
        series.append(
            {
                "hour_ts": next_ts,
                "hour_profit": round(hour_profit, 2),
                "hour_gold": hour_gold,
                "cum_profit": round(equity, 2),
                "cum_gold": total_gold,
                "cum_per_10k_gold": round(realized_eff, 2),
            }
        )

    return {
        "orders_placed": orders_placed,
        "buy_fill_rate": round(buy_fills / orders_placed, 3) if orders_placed else 0.0,
        "both_legs_fill_rate": round(both_fills / orders_placed, 3) if orders_placed else 0.0,
        "total_gold_spent": total_gold,
        "forfeited_gold": forfeited_gold,
        "forfeited_gold_pct": round(forfeited_gold / total_gold * 100.0, 2) if total_gold else 0.0,
        "total_net_profit_base": round(total_profit, 2),
        "realized_per_10k_gold": round(total_profit / total_gold * 10000.0, 2) if total_gold else 0.0,
        "max_drawdown": round(max_dd, 2),
        "series": series,
    }


def run_walk_forward_backtest(
    bars: list[RawBar],
    hours: list[int],
    catalog: MetadataCatalog,
    base_currency_id: str,
    window: int = 12,
    gold_budget: int = 50000,
    capital_budget: float = 100.0,
    spread_capture: float = 0.55,
    profile: str = "balanced",
    top_k: int = 3,
) -> dict[str, Any]:
    hours = sorted(hours)
    if len(hours) < window + 2:
        return {
            "ok": False,
            "error": f"需要至少 {window + 2} 小时历史数据才能进行滚动回测（当前仅 {len(hours)} 小时）。",
            "hours_available": len(hours),
            "required_hours": window + 2,
        }

    bars_by_hour: dict[int, list[RawBar]] = defaultdict(list)
    for b in bars:
        bars_by_hour[b.hour_ts].append(b)
    bar_idx = _index_bars(bars, base_currency_id)

    strat = _simulate_mode(
        bars_by_hour, bar_idx, hours, catalog, base_currency_id,
        window, gold_budget, capital_budget, spread_capture, profile, top_k, naive=False,
    )
    naive = _simulate_mode(
        bars_by_hour, bar_idx, hours, catalog, base_currency_id,
        window, gold_budget, capital_budget, spread_capture, profile, top_k, naive=True,
    )
    base_meta = catalog.get(base_currency_id)
    return {
        "ok": True,
        "base_id": base_currency_id,
        "base_name_sc": base_meta.name_sc,
        "window": window,
        "profile": profile,
        "top_k": top_k,
        "eval_hours": len(hours) - window,
        "start_ts": hours[window],
        "end_ts": hours[-1],
        "strategy": strat,
        "naive_max_return": naive,
    }
