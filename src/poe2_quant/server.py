"""Local HTTP JSON API server and static UI host for PoE 2 Currency Quant Workbench."""
from __future__ import annotations

import json
import mimetypes
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import collector, storage
from .advisor import (
    MAX_ACTIVE_ORDERS,
    compute_gold_metrics,
    diagnose_and_refresh_orders,
    evaluate_round_recommendations,
    get_market_snapshot,
    resolve_core_rates_e,
    summarize_round,
)
from .backtest import run_walk_forward_backtest
from .metadata import MetadataCatalog
from .pricing import orient_bar
from .strategies import (
    PRESET_PROFILES,
    normalize_weights,
    rank_dip_pathways,
    rank_spread_pathways,
    rank_triangular_pathways,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _qstr(query: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = query.get(key)
    return vals[0] if vals else default


def _qint(query: dict[str, list[str]], key: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(float(_qstr(query, key, str(default))))
    except ValueError:
        v = default
    return max(lo, min(hi, v))


def _qfloat(query: dict[str, list[str]], key: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(_qstr(query, key, str(default)))
    except ValueError:
        v = default
    return max(lo, min(hi, v))


def _opt_weights(query: dict[str, list[str]]) -> dict[str, float] | None:
    out: dict[str, float] = {}
    for k in ("gold", "speed", "safety", "ease"):
        raw = _qstr(query, f"w_{k}", "")
        if raw != "":
            try:
                out[k] = max(0.0, float(raw))
            except ValueError:
                pass
    return out or None


def _default_league(conn) -> str:
    return storage.resolve_latest_league(conn)


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or val == "":
            return default
        return max(0, int(float(val)))
    except (TypeError, ValueError):
        return default


def _load_market_context(conn, league: str, lookback_hours: int = 24) -> tuple[list[int], list[storage.RawBar]]:
    all_hours = storage.list_league_hours(conn, league)
    load_hours = all_hours[-max(12, lookback_hours):] if all_hours else []
    bars = (
        storage.load_league_bars(conn, league, start_ts=load_hours[0], end_ts=load_hours[-1])
        if load_hours
        else []
    )
    return all_hours, bars


def _status_payload(
    db_path: Path,
    catalog: MetadataCatalog,
    bg_worker: collector.BackgroundSyncWorker | None = None,
) -> dict[str, Any]:
    conn = storage.connect(db_path)
    try:
        leagues = storage.list_leagues(conn)
        default_league = storage.resolve_latest_league(conn)
        rng = storage.synced_hours_range(conn)
    finally:
        conn.close()

    bg = (
        bg_worker.status_dict()
        if bg_worker is not None
        else {
            "running": False,
            "is_syncing": False,
            "last_sync_at": None,
            "last_fetched_count": 0,
            "last_error": "",
            "poll_interval_seconds": 300,
        }
    )
    return {
        "ok": True,
        "patch": catalog.patch,
        "exchange_items_count": len(catalog.exchange_items()),
        "range": rng,
        "leagues": leagues,
        "default_league": default_league,
        "base_currencies": catalog.base_currency_list(),
        "categories": catalog.category_list(),
        "profiles": list(PRESET_PROFILES.values()),
        "background_sync": bg,
    }


def _wallet_col_for_id(catalog: MetadataCatalog, currency_id: str) -> tuple[str | None, str | None]:
    key = catalog.base_key_for(currency_id)
    if key == "divine":
        return "avail_d", "realized_bonus_d"
    if key == "chaos":
        return "avail_c", "realized_bonus_c"
    if key == "exalted":
        return "avail_e", "realized_bonus_e"
    return None, None


def _build_round_current_payload(
    db_path: Path,
    catalog: MetadataCatalog,
    league: str,
    bg_worker: collector.BackgroundSyncWorker | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    conn = storage.connect(db_path)
    try:
        resolved_league = league or _default_league(conn)
        snap = get_market_snapshot(conn, str(Path(db_path).resolve()), resolved_league, catalog, window=12)
        rates_info = snap["rates_info"]
        all_hours = snap["all_hours"]
        rng = snap["range"]
        active_round = storage.get_active_round(conn, resolved_league)
        past_rounds = storage.list_past_rounds(conn, resolved_league, limit=10)
        raw_orders = storage.list_round_orders(conn, active_round["id"]) if active_round else []
    finally:
        conn.close()

    diagnosed = (
        diagnose_and_refresh_orders(
            raw_orders,
            [],
            all_hours,
            catalog,
            rates_info,
            now_ts=now_ts,
            bands_12=snap["bands_12"],
        )
        if active_round
        else []
    )
    active_orders = [o for o in diagnosed if o["status"] in ("placed", "holding")]
    closed_orders = [o for o in diagnosed if o["status"] in ("filled", "cancelled")]
    priority = {"cancel_drifted": 0, "cancel_stale": 1, "place_sell": 2, "wait": 3}
    active_orders.sort(key=lambda o: (priority.get(o.get("advice_code", "wait"), 9), -int(o.get("id", 0))))

    recs: list[dict[str, Any]] = []
    rec_empty_reason = "none"
    summary: dict[str, Any] | None = None
    if active_round:
        avail_wallet = {
            "divine": int(active_round["avail_d"]),
            "chaos": int(active_round["avail_c"]),
            "exalted": int(active_round["avail_e"]),
        }
        recs, rec_empty_reason = evaluate_round_recommendations(
            bars=[],
            all_hours=all_hours,
            catalog=catalog,
            avail_wallet=avail_wallet,
            active_orders=active_orders,
            rates_info=rates_info,
            max_items=None,
            window=12,
            snapshot=snap,
            closed_orders=closed_orders,
            now_ts=now_ts,
        )
        summary = summarize_round(active_round, diagnosed, rates_info)

    bg = (
        bg_worker.status_dict()
        if bg_worker is not None
        else {
            "running": False,
            "is_syncing": False,
            "last_sync_at": None,
            "last_fetched_count": 0,
            "last_error": "",
            "poll_interval_seconds": 90,
        }
    )

    return {
        "ok": True,
        "league": resolved_league,
        "range": rng,
        "rates_e": rates_info["by_key"],
        "core_ids": rates_info["ids"],
        "items": {cid: catalog.get(cid).to_dict() for cid in ({r["item_id"] for r in recs} | set(rates_info["ids"].values()))},
        "bands_12": {
            f"{item}|{key}": {k: band[k] for k in ("sell_lo", "sell_hi", "active_ratio", "bid_support_ratio", "trend_pct", "hourly_rate_x")}
            for item in ({r["item_id"] for r in recs} | {o["pay_currency_id"] for o in active_orders if o["status"] == "holding"})
            for key, cid in rates_info["ids"].items()
            if (band := snap["bands_12"].get((item, cid)))
        },
        "latest_hour_ts": rates_info["latest_hour_ts"],
        "background_sync": bg,
        "active_round": active_round,
        "summary": summary,
        "active_orders": active_orders,
        "closed_orders": closed_orders,
        "recommendations": recs,
        "rec_empty_reason": rec_empty_reason,
        "past_rounds": past_rounds,
    }


def dispatch_api(
    method: str,
    path: str,
    query: dict[str, list[str]],
    body: dict[str, Any] | None,
    db_path: Path,
    catalog: MetadataCatalog,
    bg_worker: collector.BackgroundSyncWorker | None = None,
    now_ts: int | None = None,
) -> tuple[int, dict[str, Any]]:
    """Pure request dispatcher callable directly in unit tests without binding a socket."""
    method = method.upper()
    payload_body = body or {}

    if method == "GET" and path == "/api/status":
        return 200, _status_payload(db_path, catalog, bg_worker=bg_worker)

    if method == "POST" and path == "/api/sync":
        hours = max(1, min(168, int(payload_body.get("hours") or 24)))
        sync_res = collector.sync_hours(hours=hours, db_path=db_path)
        return 200, {"ok": True, "sync": sync_res, "status": _status_payload(db_path, catalog, bg_worker=bg_worker)}

    # ------------------------------------------------------------------
    # Passive round-based trading endpoints
    # ------------------------------------------------------------------
    if method == "GET" and path == "/api/round/current":
        league = _qstr(query, "league", "")
        return 200, _build_round_current_payload(db_path, catalog, league, bg_worker=bg_worker, now_ts=now_ts)

    if method == "POST" and path == "/api/round/start":
        d_amt = _safe_int(payload_body.get("d"), 0)
        c_amt = _safe_int(payload_body.get("c"), 0)
        e_amt = _safe_int(payload_body.get("e"), 0)
        if d_amt + c_amt + e_amt <= 0:
            return 400, {"error": "请至少填写一种可交易仓位（D / C / E 合计需大于 0）。"}

        conn = storage.connect(db_path)
        try:
            league = str(payload_body.get("league") or "").strip() or _default_league(conn)
            existing = storage.get_active_round(conn, league)
            if existing is not None:
                return 409, {"error": "当前已有进行中的轮次，请先结束本轮再开启新一轮。"}
            snap = get_market_snapshot(conn, str(Path(db_path).resolve()), league, catalog, window=12)
            rates_info = snap["rates_info"]
            storage.create_round(
                conn,
                league=league,
                start_d=d_amt,
                start_c=c_amt,
                start_e=e_amt,
                start_rates=rates_info["by_key"],
                started_at=now_ts,
            )
        finally:
            conn.close()
        return 200, _build_round_current_payload(db_path, catalog, league, bg_worker=bg_worker, now_ts=now_ts)

    if method == "POST" and path == "/api/round/wallet":
        conn = storage.connect(db_path)
        try:
            league = str(payload_body.get("league") or "").strip() or _default_league(conn)
            active = storage.get_active_round(conn, league)
            if not active:
                return 404, {"error": "当前没有进行中的轮次。"}
            ad = _safe_int(payload_body.get("avail_d"), active["avail_d"]) if "avail_d" in payload_body else None
            ac = _safe_int(payload_body.get("avail_c"), active["avail_c"]) if "avail_c" in payload_body else None
            ae = _safe_int(payload_body.get("avail_e"), active["avail_e"]) if "avail_e" in payload_body else None
            storage.update_round_wallet(conn, active["id"], avail_d=ad, avail_c=ac, avail_e=ae)
        finally:
            conn.close()
        return 200, _build_round_current_payload(db_path, catalog, league, bg_worker=bg_worker, now_ts=now_ts)

    if method == "POST" and path == "/api/round/order/place":
        conn = storage.connect(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            league = str(payload_body.get("league") or "").strip() or _default_league(conn)
            active = storage.get_active_round(conn, league)
            if not active:
                return 404, {"error": "请先输入仓位开启本轮交易。"}

            orders = storage.list_round_orders(conn, active["id"])
            if sum(o["status"] in ("placed", "holding") for o in orders) >= MAX_ACTIVE_ORDERS:
                return 409, {"error": "在途订单已满 10 笔"}
            pay_id = str(payload_body.get("pay_currency_id") or "")
            recv_id = str(payload_body.get("recv_currency_id") or "")
            pay_qty = _safe_int(payload_body.get("pay_qty"), 0)
            recv_min = _safe_int(payload_body.get("recv_qty_min"), 0)
            recv_max = max(recv_min, _safe_int(payload_body.get("recv_qty_max"), recv_min))
            if not pay_id or not recv_id or pay_qty < 1 or recv_min < 1:
                return 400, {"error": "订单参数不完整。"}

            avail_col, _ = _wallet_col_for_id(catalog, pay_id)
            if avail_col is None:
                return 400, {"error": "仅支持从 D / C / E 可用仓位发起买单。"}
            cur_avail = int(active[avail_col])
            if pay_qty > cur_avail:
                return 400, {"error": f"可用仓位不足（当前可用 {cur_avail}，尝试锁定 {pay_qty}）。"}

            snap = get_market_snapshot(conn, str(Path(db_path).resolve()), league, catalog, window=12)
            rates_info = snap["rates_info"]
            pay_e = float(rates_info["by_id"].get(pay_id, 1.0))
            entry_cost_e = float(payload_body.get("entry_cost_e") or (pay_qty * pay_e))
            unit_recv_e = entry_cost_e / max(1.0, 0.5 * (recv_min + recv_max))
            g1 = compute_gold_metrics(catalog, recv_id, recv_min, recv_max, entry_cost_e, unit_recv_e)

            storage.update_round_wallet(conn, active["id"], **{avail_col: cur_avail - pay_qty})
            ts_now = int(now_ts if now_ts is not None else time.time())
            storage.insert_order(
                conn,
                {
                    "round_id": active["id"],
                    "leg": 1,
                    "strategy": str(payload_body.get("strategy") or "interval_flip"),
                    "status": "placed",
                    "pay_currency_id": pay_id,
                    "pay_qty": pay_qty,
                    "bonus_pay_qty": 0,
                    "recv_currency_id": recv_id,
                    "recv_qty_min": recv_min,
                    "recv_qty_max": recv_max,
                    "target_sell_currency_id": payload_body.get("target_sell_currency_id") or pay_id,
                    "target_sell_price_lo": payload_body.get("target_sell_price_lo"),
                    "target_sell_price_hi": payload_body.get("target_sell_price_hi"),
                    "est_profit_e_min": float(payload_body.get("est_profit_e_min") or 0.0),
                    "est_profit_e_max": float(payload_body.get("est_profit_e_max") or 0.0),
                    "gold_min": g1["gold_min"],
                    "gold_max": g1["gold_max"],
                    "gold_weight": float(payload_body.get("gold_weight") or g1["gold_weight"]),
                    "est_wait_minutes": float(payload_body.get("est_wait_minutes") or 30.0),
                    "entry_cost_e": entry_cost_e,
                    "ref_price_lo": payload_body.get("buy_price_lo"),
                    "ref_price_hi": payload_body.get("buy_price_hi"),
                    "invalidation_text": str(payload_body.get("invalidation_text") or ""),
                    "rationale_text": str(payload_body.get("rationale_text") or ""),
                    "created_at": ts_now,
                    "updated_at": ts_now,
                },
            )
        finally:
            conn.close()
        return 200, _build_round_current_payload(db_path, catalog, league, bg_worker=bg_worker, now_ts=now_ts)

    if method == "POST" and path == "/api/round/order/act":
        order_id = _safe_int(payload_body.get("order_id"), 0)
        action = str(payload_body.get("action") or "").strip()
        if order_id < 1 or action not in ("fill", "cancel", "place_sell", "abandon"):
            return 400, {"error": "无效的订单操作请求。"}

        ts_now = int(now_ts if now_ts is not None else time.time())
        conn = storage.connect(db_path)
        try:
            order = storage.get_order(conn, order_id)
            if not order:
                return 404, {"error": "订单不存在。"}
            round_row = conn.execute(
                "SELECT * FROM trading_rounds WHERE id = ?", (int(order["round_id"]),)
            ).fetchone()
            if not round_row or round_row["status"] != "active":
                return 409, {"error": "所属轮次已结束，无法修改订单状态。"}
            active = dict(round_row)
            league = str(active["league"])
            leg = int(order["leg"])
            status = str(order["status"])

            snap = get_market_snapshot(conn, str(Path(db_path).resolve()), league, catalog, window=12)
            all_hours = snap["all_hours"]
            rates_info = snap["rates_info"]

            manual = "actual_pay" in payload_body or "actual_recv" in payload_body
            if manual:
                pay, recv = payload_body.get("actual_pay"), payload_body.get("actual_recv")
                currency = payload_body.get("sell_currency_id") or order["recv_currency_id"]
                if not all(type(v) is int and 0 < v < 2**53 for v in (pay, recv)) or pay > order["pay_qty"]:
                    return 400, {"error": "请输入有效的实际支付和收到数量"}
                if payload_body.get("expected_qty") != order["pay_qty"] or payload_body.get("expected_status") != status:
                    return 409, {"error": "订单已变化，请重新确认"}
                if leg == 2 and (currency not in rates_info["ids"].values() or
                                 (status == "placed" and currency != order["recv_currency_id"])):
                    return 400, {"error": "卖出币种与订单不符"}
                if action == "place_sell":
                    if pay != order["pay_qty"]:
                        return 400, {"error": "挂单数量与持仓不符"}
                    payload_body.update(recv_qty_min=recv, recv_qty_max=recv, sell_price_lo=recv/pay, sell_price_hi=recv/pay)

            if action == "place_sell":
                if status != "holding":
                    return 409, {"error": "只有待售持仓可以标记为已挂卖单。"}
                diag = diagnose_and_refresh_orders(
                    [order], [], all_hours, catalog, rates_info, now_ts=ts_now, bands_12=snap["bands_12"]
                )[0]
                sell_cid = str(payload_body.get("sell_currency_id") or diag.get("live_sell_currency_id") or rates_info["ids"]["exalted"])
                recv_min = _safe_int(payload_body.get("recv_qty_min"), int(diag.get("live_sell_recv_min") or 1))
                recv_max = max(recv_min, _safe_int(payload_body.get("recv_qty_max"), int(diag.get("live_sell_recv_max") or recv_min)))
                sell_lo = payload_body.get("sell_price_lo")
                sell_hi = payload_body.get("sell_price_hi")
                if sell_lo is None:
                    sell_lo = diag.get("live_sell_price_lo")
                if sell_hi is None:
                    sell_hi = diag.get("live_sell_price_hi")
                q_e = float(rates_info["by_id"].get(sell_cid, 1.0))
                g2 = compute_gold_metrics(catalog, sell_cid, max(1, recv_min), max(1, recv_max), max(1.0, recv_max * q_e), q_e)
                storage.update_order(
                    conn,
                    order_id,
                    {
                        "status": "placed",
                        "target_sell_currency_id": sell_cid,
                        "target_sell_price_lo": sell_lo, "target_sell_price_hi": sell_hi,
                        "est_profit_e_min": recv_min * q_e - order["entry_cost_e"],
                        "est_profit_e_max": recv_max * q_e - order["entry_cost_e"],
                        "recv_currency_id": sell_cid,
                        "recv_qty_min": max(1, recv_min),
                        "recv_qty_max": max(1, recv_max),
                        "ref_price_lo": sell_lo,
                        "ref_price_hi": sell_hi,
                        "gold_min": int(order.get("gold_min") or 0) + g2["gold_min"],
                        "gold_max": int(order.get("gold_max") or 0) + g2["gold_max"],
                        "gold_weight": g2["gold_weight"],
                        "updated_at": ts_now,
                    },
                )

            elif action == "cancel":
                if status != "placed":
                    return 409, {"error": "只有挂单中的订单可以撤单。"}
                if leg == 1:
                    avail_col, _ = _wallet_col_for_id(catalog, order["pay_currency_id"])
                    if avail_col is not None:
                        storage.update_round_wallet(
                            conn, active["id"], **{avail_col: int(active[avail_col]) + int(order["pay_qty"])}
                        )
                    storage.update_order(
                        conn,
                        order_id,
                        {"status": "cancelled", "updated_at": ts_now, "closed_at": ts_now},
                    )
                else:
                    # Leg 2 cancellation returns the intermediate item to inventory (NOT E!).
                    # Keep accumulated gold spent as sunk cost and revert status to 'holding'.
                    storage.update_order(
                        conn,
                        order_id,
                        {"status": "holding", "updated_at": ts_now, "closed_at": None},
                    )

            elif action == "abandon":
                if status != "holding":
                    return 409, {"error": "只有待售持仓可以标记放弃跟踪。"}
                storage.update_order(
                    conn,
                    order_id,
                    {"status": "cancelled", "updated_at": ts_now, "closed_at": ts_now},
                )

            elif action == "fill":
                if status not in ("placed", "holding"):
                    return 409, {"error": "该订单已关闭。"}
                if manual:
                    remaining = order["pay_qty"] - pay
                    cost = order["entry_cost_e"] * pay / order["pay_qty"]
                    if leg == 1 and remaining:
                        col, _ = _wallet_col_for_id(catalog, order["pay_currency_id"])
                        active[col] += remaining
                        storage.update_round_wallet(conn, active["id"], **{col: active[col]})
                    elif leg == 2 and remaining:
                        storage.insert_order(conn, dict(order, status="holding", pay_qty=remaining,
                            bonus_pay_qty=0, entry_cost_e=order["entry_cost_e"]-cost,
                            recv_qty_min=0, recv_qty_max=0, gold_min=0, gold_max=0,
                            closed_at=None, created_at=ts_now, updated_at=ts_now))
                    changes = dict(pay_qty=pay, bonus_pay_qty=0, recv_qty_min=recv, recv_qty_max=recv, entry_cost_e=cost)
                    if leg == 2:
                        pnl = recv * rates_info["by_id"][currency] - cost
                        changes.update(recv_currency_id=currency, target_sell_currency_id=currency,
                                       est_profit_e_min=pnl, est_profit_e_max=pnl)
                    storage.update_order(conn, order_id, changes)
                    order.update(changes)
                if leg == 1:
                    storage.update_order(
                        conn,
                        order_id,
                        {"status": "filled", "updated_at": ts_now, "closed_at": ts_now},
                    )
                    recv_col, bonus_col = _wallet_col_for_id(catalog, order["recv_currency_id"])
                    if recv_col is not None and bonus_col is not None:
                        bonus_add = max(0, int(order["recv_qty_max"]) - int(order["recv_qty_min"]))
                        storage.update_round_wallet(
                            conn,
                            active["id"],
                            **{
                                recv_col: int(active[recv_col]) + int(order["recv_qty_min"]),
                                bonus_col: int(active[bonus_col]) + bonus_add,
                            },
                        )
                    else:
                        # Create leg-2 holding order using conservative lower-bound quantity.
                        qty_min = int(order["recv_qty_min"])
                        bonus_qty = max(0, int(order["recv_qty_max"]) - qty_min)
                        target_sell = order.get("target_sell_currency_id") or rates_info["ids"]["exalted"]
                        storage.insert_order(
                            conn,
                            {
                                "round_id": active["id"],
                                "parent_order_id": order["id"],
                                "leg": 2,
                                "strategy": order["strategy"],
                                "status": "holding",
                                "pay_currency_id": order["recv_currency_id"],
                                "pay_qty": qty_min,
                                "bonus_pay_qty": bonus_qty,
                                "recv_currency_id": target_sell,
                                "recv_qty_min": 0,
                                "recv_qty_max": 0,
                                "target_sell_currency_id": target_sell,
                                "target_sell_price_lo": order.get("target_sell_price_lo"),
                                "target_sell_price_hi": order.get("target_sell_price_hi"),
                                "est_profit_e_min": float(order.get("est_profit_e_min") or 0.0),
                                "est_profit_e_max": float(order.get("est_profit_e_max") or 0.0),
                                "gold_min": 0,
                                "gold_max": 0,
                                "gold_weight": float(order.get("gold_weight") or 0.0),
                                "est_wait_minutes": float(order.get("est_wait_minutes") or 30.0),
                                "entry_cost_e": float(order.get("entry_cost_e") or 0.0),
                                "ref_price_lo": order.get("target_sell_price_lo"),
                                "ref_price_hi": order.get("target_sell_price_hi"),
                                "invalidation_text": "",
                                "rationale_text": "第 1 腿买单成交后自动转入待售持仓（按保守下沿数量推算）",
                                "created_at": ts_now,
                                "updated_at": ts_now,
                            },
                        )
                else:
                    # Leg 2 filled: if user clicked directly from 'holding', compute live sell band first.
                    recv_cid = order["recv_currency_id"]
                    r_min = int(order.get("recv_qty_min") or 0)
                    r_max = int(order.get("recv_qty_max") or 0)
                    if not manual and (status == "holding" or r_min <= 0):
                        diag = diagnose_and_refresh_orders(
                            [order], [], all_hours, catalog, rates_info, now_ts=ts_now, bands_12=snap["bands_12"]
                        )[0]
                        recv_cid = str(diag.get("live_sell_currency_id") or recv_cid)
                        r_min = max(0, int(diag.get("live_sell_recv_min") or 0))
                        r_max = max(r_min, int(diag.get("live_sell_recv_max") or r_min))
                    storage.update_order(
                        conn,
                        order_id,
                        {
                            "status": "filled",
                            "recv_currency_id": recv_cid,
                            "recv_qty_min": r_min,
                            "recv_qty_max": r_max,
                            "updated_at": ts_now,
                            "closed_at": ts_now,
                        },
                    )
                    recv_col, bonus_col = _wallet_col_for_id(catalog, recv_cid)
                    if recv_col is not None and bonus_col is not None:
                        bonus_add = max(0, r_max - r_min)
                        storage.update_round_wallet(
                            conn,
                            active["id"],
                            **{
                                recv_col: int(active[recv_col]) + r_min,
                                bonus_col: int(active[bonus_col]) + bonus_add,
                            },
                        )
        finally:
            conn.close()
        return 200, _build_round_current_payload(db_path, catalog, league, bg_worker=bg_worker, now_ts=now_ts)

    if method == "POST" and path == "/api/round/end":
        conn = storage.connect(db_path)
        try:
            league = str(payload_body.get("league") or "").strip() or _default_league(conn)
            active = storage.get_active_round(conn, league)
            if not active:
                return 404, {"error": "当前没有进行中的轮次。"}
            ts_now = int(now_ts if now_ts is not None else time.time())
            snap = get_market_snapshot(conn, str(Path(db_path).resolve()), league, catalog, window=12)
            all_hours = snap["all_hours"]
            rates_info = snap["rates_info"]
            raw_orders = storage.list_round_orders(conn, active["id"])

            # Release any still-placed leg-1 funds on close so end summary reflects unlocked D/C/E accurately.
            avail_updates = {
                "avail_d": int(active["avail_d"]),
                "avail_c": int(active["avail_c"]),
                "avail_e": int(active["avail_e"]),
            }
            for o in raw_orders:
                if o["status"] == "placed":
                    if int(o["leg"]) == 1:
                        col, _ = _wallet_col_for_id(catalog, o["pay_currency_id"])
                        if col is not None:
                            avail_updates[col] += int(o["pay_qty"])
                        storage.update_order(conn, o["id"], {"status": "cancelled", "updated_at": ts_now, "closed_at": ts_now})
                    else:
                        storage.update_order(conn, o["id"], {"status": "holding", "updated_at": ts_now})

            storage.update_round_wallet(conn, active["id"], **avail_updates)
            refreshed_round = dict(active)
            refreshed_round.update(avail_updates)
            refreshed_orders = diagnose_and_refresh_orders(
                storage.list_round_orders(conn, active["id"]),
                [],
                all_hours,
                catalog,
                rates_info,
                now_ts=ts_now,
                bands_12=snap["bands_12"],
            )

            actual_wallet = None
            if any(k in payload_body and payload_body[k] not in (None, "") for k in ("actual_d", "actual_c", "actual_e")):
                actual_wallet = {
                    "d": _safe_int(payload_body.get("actual_d"), 0),
                    "c": _safe_int(payload_body.get("actual_c"), 0),
                    "e": _safe_int(payload_body.get("actual_e"), 0),
                }
            end_summary = summarize_round(refreshed_round, refreshed_orders, rates_info, actual_wallet=actual_wallet)
            ended = storage.finish_round(conn, active["id"], end_summary=end_summary, ended_at=ts_now)
        finally:
            conn.close()
        state_payload = _build_round_current_payload(db_path, catalog, league, bg_worker=bg_worker, now_ts=now_ts)
        state_payload["ended_round"] = ended
        return 200, state_payload

    if method == "POST" and path == "/api/round/history/clear":
        conn = storage.connect(db_path)
        try:
            league = str(payload_body.get("league") or "").strip() or _default_league(conn)
            cleared = storage.clear_past_rounds(conn, league)
        finally:
            conn.close()
        state_payload = _build_round_current_payload(db_path, catalog, league, bg_worker=bg_worker, now_ts=now_ts)
        state_payload["cleared_rounds"] = cleared
        return 200, state_payload

    # ------------------------------------------------------------------
    # Existing full-market exploration & backtest endpoints
    # ------------------------------------------------------------------
    if method == "GET" and path == "/api/recommendations":
        conn = storage.connect(db_path)
        try:
            league = _qstr(query, "league", "") or _default_league(conn)
            base_key = _qstr(query, "base", "exalted")
            base_id = catalog.resolve_base_id(base_key)
            gold_budget = _qint(query, "gold", 50000, 1000, 10_000_000)
            capital_budget = _qfloat(query, "capital", 100.0, 1.0, 1_000_000.0)
            window = _qint(query, "window", 12, 4, 72)
            spread_capture = _qfloat(query, "spread_capture", 0.55, 0.1, 1.0)
            profile = _qstr(query, "profile", "balanced")
            category = _qstr(query, "category", "")
            custom_w = _opt_weights(query)
            weights = normalize_weights(profile, custom_w)

            all_hours = storage.list_league_hours(conn, league)
            window_hours = all_hours[-window:] if len(all_hours) >= window else all_hours
            load_hours = all_hours[-max(window, 24):] if all_hours else []
            bars = (
                storage.load_league_bars(conn, league, start_ts=load_hours[0], end_ts=load_hours[-1])
                if load_hours
                else []
            )
            rng = storage.synced_hours_range(conn, league)
        finally:
            conn.close()

        spread = rank_spread_pathways(
            bars=bars,
            window_hours=window_hours,
            catalog=catalog,
            base_currency_id=base_id,
            gold_budget=gold_budget,
            capital_budget=capital_budget,
            spread_capture=spread_capture,
            profile=profile,
            custom_weights=custom_w,
            category_filter=category,
        )
        tri = rank_triangular_pathways(
            bars=bars,
            window_hours=window_hours,
            catalog=catalog,
            base_currency_id=base_id,
            gold_budget=gold_budget,
            capital_budget=capital_budget,
            profile=profile,
            custom_weights=custom_w,
            limit=40,
        )
        dips = rank_dip_pathways(
            bars=bars,
            all_hours=load_hours,
            catalog=catalog,
            base_currency_id=base_id,
            gold_budget=gold_budget,
            capital_budget=capital_budget,
            profile=profile,
            custom_weights=custom_w,
            category_filter=category,
        )

        top = spread[0] if spread else None
        deep_count = sum(1 for x in spread if x["score_safety"] >= 70 and x["two_sided_ratio"] >= 0.75)
        pareto_count = sum(1 for x in spread if x.get("is_pareto"))
        base_meta = catalog.get(base_id)

        return 200, {
            "meta": {
                "league": league,
                "base_key": catalog.base_key_for(base_id),
                "base_id": base_id,
                "base_name_sc": base_meta.name_sc,
                "base_name_en": base_meta.name_en,
                "base_gold_fee": base_meta.gold_fee,
                "gold_budget": gold_budget,
                "capital_budget": capital_budget,
                "window_hours_requested": window,
                "window_hours_actual": len(window_hours),
                "spread_capture": spread_capture,
                "profile": profile,
                "weights": {k: round(v, 3) for k, v in weights.items()},
                "category": category,
                "range": rng,
                "patch": catalog.patch,
            },
            "summary": {
                "spread_count": len(spread),
                "deep_safe_count": deep_count,
                "pareto_count": pareto_count,
                "triangular_count": len(tri),
                "dip_count": len(dips),
                "top_name_sc": top["name_sc"] if top else "",
                "top_score": top["score_total"] if top else 0.0,
                "top_adj_gold_eff": top["adj_gold_eff"] if top else 0.0,
                "top_est_fill_minutes": top["est_fill_minutes"] if top else 0.0,
                "top_hourly_slot_profit": top["hourly_slot_profit"] if top else 0.0,
            },
            "spread_pathways": spread[:100],
            "triangular_pathways": tri,
            "dip_pathways": dips[:50],
        }

    if method == "GET" and path == "/api/pair":
        conn = storage.connect(db_path)
        try:
            league = _qstr(query, "league", "") or _default_league(conn)
            item_id = _qstr(query, "item_id", "")
            base_id = catalog.resolve_base_id(_qstr(query, "base", "exalted"))
            hours = _qint(query, "hours", 72, 6, 168)
            if not item_id:
                return 400, {"error": "Missing item_id"}
            raw_bars = storage.load_pair_history(conn, league, item_id, base_id, limit_hours=hours)
        finally:
            conn.close()

        series = []
        for b in raw_bars:
            ob = orient_bar(b, item_id)
            if not ob:
                continue
            series.append(
                {
                    "hour_ts": ob.hour_ts,
                    "traded": ob.traded,
                    "vol_item": ob.vol_target,
                    "vol_base": ob.vol_quote,
                    "low_stock_item": ob.low_stock_target,
                    "high_stock_item": ob.high_stock_target,
                    "low_stock_base": ob.low_stock_quote,
                    "high_stock_base": ob.high_stock_quote,
                    "p_min": round(ob.p_min, 6) if ob.p_min is not None else None,
                    "p_vwap": round(ob.p_vwap, 6) if ob.p_vwap is not None else None,
                    "p_max": round(ob.p_max, 6) if ob.p_max is not None else None,
                }
            )
        return 200, {
            "league": league,
            "item": catalog.get(item_id).to_dict(),
            "base": catalog.get(base_id).to_dict(),
            "series": series,
        }

    if method == "GET" and path == "/api/backtest":
        conn = storage.connect(db_path)
        try:
            league = _qstr(query, "league", "") or _default_league(conn)
            base_id = catalog.resolve_base_id(_qstr(query, "base", "exalted"))
            gold_budget = _qint(query, "gold", 50000, 1000, 10_000_000)
            capital_budget = _qfloat(query, "capital", 100.0, 1.0, 1_000_000.0)
            window = _qint(query, "window", 12, 4, 48)
            spread_capture = _qfloat(query, "spread_capture", 0.55, 0.1, 1.0)
            profile = _qstr(query, "profile", "balanced")
            top_k = _qint(query, "top_k", 3, 1, 10)
            all_hours = storage.list_league_hours(conn, league)
            bars = (
                storage.load_league_bars(conn, league, start_ts=all_hours[0], end_ts=all_hours[-1])
                if all_hours
                else []
            )
        finally:
            conn.close()

        result = run_walk_forward_backtest(
            bars=bars,
            hours=all_hours,
            catalog=catalog,
            base_currency_id=base_id,
            window=window,
            gold_budget=gold_budget,
            capital_budget=capital_budget,
            spread_capture=spread_capture,
            profile=profile,
            top_k=top_k,
        )
        return 200, result

    return 404, {"error": f"Unknown route: {method} {path}"}


def make_handler(
    db_path: Path,
    catalog: MetadataCatalog,
    bg_worker: collector.BackgroundSyncWorker | None = None,
):
    class WorkbenchHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _serve_static(self, rel_path: str) -> None:
            target = (STATIC_DIR / rel_path.lstrip("/")).resolve()
            if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
                self._send_json(404, {"error": "Not found"})
                return
            mime, _ = mimetypes.guess_type(target.name)
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                status, payload = dispatch_api(
                    "GET",
                    parsed.path,
                    parse_qs(parsed.query),
                    None,
                    db_path,
                    catalog,
                    bg_worker=bg_worker,
                )
                self._send_json(status, payload)
                return
            if parsed.path in ("/", "/index.html"):
                self._serve_static("index.html")
            else:
                self._serve_static(parsed.path)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if not parsed.path.startswith("/api/"):
                self._send_json(404, {"error": "Not found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw_body.decode("utf-8"))
            except ValueError:
                self._send_json(400, {"error": "Invalid JSON body"})
                return
            status, payload = dispatch_api(
                "POST",
                parsed.path,
                parse_qs(parsed.query),
                body,
                db_path,
                catalog,
                bg_worker=bg_worker,
            )
            self._send_json(status, payload)

    return WorkbenchHandler


def serve(host: str = "127.0.0.1", port: int = 8765, db_path: Path | None = None) -> None:
    resolved_db = Path(db_path or storage.DEFAULT_DB_PATH).resolve()
    catalog = MetadataCatalog.from_file()

    def _warm_cache() -> None:
        conn = storage.connect(resolved_db)
        try:
            lg = storage.resolve_latest_league(conn)
            get_market_snapshot(conn, str(resolved_db), lg, catalog, window=12)
        finally:
            conn.close()

    # Warm once before accepting requests so the very first click is instant.
    try:
        _warm_cache()
    except Exception:  # noqa: BLE001
        pass

    bg_worker = collector.BackgroundSyncWorker(
        db_path=resolved_db,
        initial_hours=48,
        poll_interval_seconds=90,
        on_synced=_warm_cache,
    )
    bg_worker.start()
    httpd = ThreadingHTTPServer((host, port), make_handler(resolved_db, catalog, bg_worker=bg_worker))
    print(
        f"PoE 2 Passive Trading listening on http://{host}:{port} "
        f"(db={resolved_db}, patch={catalog.patch}, bg_sync=on)",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        bg_worker.stop()
        httpd.server_close()
