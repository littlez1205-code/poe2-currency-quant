from __future__ import annotations

from pathlib import Path

from poe2_quant import storage
from poe2_quant.advisor import (
    build_clean_pair_band,
    diagnose_and_refresh_orders,
    recommend_for_round,
    resolve_core_rates_e,
)
from poe2_quant.metadata import BASE_CURRENCIES, MetadataCatalog
from poe2_quant.pricing import orient_bar
from poe2_quant.server import dispatch_api


def _make_catalog() -> MetadataCatalog:
    ex = BASE_CURRENCIES["exalted"]
    div = BASE_CURRENCIES["divine"]
    chaos = BASE_CURRENCIES["chaos"]
    return MetadataCatalog(
        {
            "patch": "1.0.0.5.3",
            "base_currencies": BASE_CURRENCIES,
            "categories": {"Currency": {"index": 0, "id": "Currency", "name_en": "Currency", "name_sc": "通货", "name_tc": "通貨"}},
            "items": {
                ex: {"item_id": ex, "name_en": "Exalted Orb", "name_sc": "崇高石", "name_tc": "崇高石", "category_id": "Currency", "gold_fee": 120, "fee_known": True},
                div: {"item_id": div, "name_en": "Divine Orb", "name_sc": "神圣石", "name_tc": "神聖石", "category_id": "Currency", "gold_fee": 800, "fee_known": True},
                chaos: {"item_id": chaos, "name_en": "Chaos Orb", "name_sc": "混沌石", "name_tc": "混沌石", "category_id": "Currency", "gold_fee": 160, "fee_known": True},
                "orb_annul": {"item_id": "orb_annul", "name_en": "Orb of Annulment", "name_sc": "无效石", "name_tc": "無效石", "category_id": "Currency", "gold_fee": 1000, "fee_known": True},
                "good_core": {"item_id": "good_core", "name_en": "Good Core", "name_sc": "稳健核心", "name_tc": "穩健核心", "category_id": "Currency", "gold_fee": 300, "fee_known": True},
                "dust_item": {"item_id": "dust_item", "name_en": "Cheap Dust", "name_sc": "廉价灰尘", "name_tc": "廉價灰塵", "category_id": "Currency", "gold_fee": 10, "fee_known": True},
            },
        }
    )


def _seed_market(db_path: Path, n_hours: int = 16) -> list[int]:
    ex = BASE_CURRENCIES["exalted"]
    div = BASE_CURRENCIES["divine"]
    chaos = BASE_CURRENCIES["chaos"]
    conn = storage.connect(db_path)
    hours = [1797700000 + i * 3600 for i in range(n_hours)]
    for i, ts in enumerate(hours):
        # Healthy oscillating core: VWAP fluctuates between 28 and 34 E
        px = 28 + (i % 7)
        markets = [
            {
                "league": "TestLeague",
                "market_pair": [div, ex],
                "volume_traded": {div: 100, ex: 30000},
                "lowest_stock": {div: 500, ex: 100000},
                "highest_stock": {div: 700, ex: 150000},
                "lowest_ratio": {div: 1, ex: 295},
                "highest_ratio": {div: 1, ex: 305},
            },
            {
                "league": "TestLeague",
                "market_pair": [chaos, ex],
                "volume_traded": {chaos: 1000, ex: 15000},
                "lowest_stock": {chaos: 5000, ex: 50000},
                "highest_stock": {chaos: 6000, ex: 70000},
                "lowest_ratio": {chaos: 1, ex: 14},
                "highest_ratio": {chaos: 1, ex: 16},
            },
            {
                "league": "TestLeague",
                "market_pair": ["good_core", ex],
                "volume_traded": {"good_core": 200, ex: 200 * px},
                "lowest_stock": {"good_core": 400, ex: 8000},
                "highest_stock": {"good_core": 600, ex: 12000},
                "lowest_ratio": {"good_core": 1, ex: 1},  # 1:1 fat-finger pollution!
                "highest_ratio": {"good_core": 1, ex: px + 2},
            },
            {
                "league": "TestLeague",
                "market_pair": ["orb_annul", chaos],
                "volume_traded": {"orb_annul": 500, chaos: 3650},
                "lowest_stock": {"orb_annul": 2000, chaos: 15000},
                "highest_stock": {"orb_annul": 2500, chaos: 20000},
                "lowest_ratio": {"orb_annul": 1, chaos: 1},  # 1:1 fat-finger fill
                "highest_ratio": {"orb_annul": 1, chaos: 8},
            },
            {
                "league": "TestLeague",
                "market_pair": ["dust_item", ex],
                "volume_traded": {"dust_item": 5000, ex: 1000},
                "lowest_stock": {"dust_item": 20000, ex: 1000},
                "highest_stock": {"dust_item": 30000, ex: 2000},
                "lowest_ratio": {"dust_item": 5, ex: 1},
                "highest_ratio": {"dust_item": 4, ex: 1},
            },
        ]
        storage.save_snapshot(conn, ts, ts + 3600, markets, fetched_at=ts + 300)
    conn.close()
    return hours


def test_clean_pair_band_filters_1_to_1_fat_finger_pollution(tmp_path: Path):
    db_path = tmp_path / "band.sqlite3"
    hours = _seed_market(db_path, n_hours=12)
    conn = storage.connect(db_path)
    bars = storage.load_pair_history(conn, "TestLeague", "orb_annul", BASE_CURRENCIES["chaos"], limit_hours=12)
    conn.close()
    oriented = [orient_bar(b, "orb_annul") for b in bars]
    oriented = [o for o in oriented if o is not None]
    band = build_clean_pair_band(oriented, len(hours))
    assert band is not None
    # Normal VWAP is ~7.3 C; buy_lo must NOT collapse toward 1:1 fat-finger fills.
    assert band["buy_lo"] >= 5.5
    assert band["buy_hi"] <= 7.4
    assert band["sell_hi"] <= 8.5


def test_empty_recommendations_when_wallet_empty_or_no_qualified_items(tmp_path: Path):
    db_path = tmp_path / "empty.sqlite3"
    hours = _seed_market(db_path, n_hours=12)
    cat = _make_catalog()
    conn = storage.connect(db_path)
    bars = storage.load_league_bars(conn, "TestLeague")
    conn.close()

    # Zero wallet -> empty list
    recs_zero = recommend_for_round(bars, hours, cat, {"divine": 0, "chaos": 0, "exalted": 0}, [])
    assert recs_zero == []

    # Tiny wallet (1 E) -> cannot meet min profit or buy meaningful >=1E swing
    recs_tiny = recommend_for_round(bars, hours, cat, {"divine": 0, "chaos": 0, "exalted": 1}, [])
    assert recs_tiny == []


def test_full_round_lifecycle_with_leg2_cancel_rollback_and_stale_alerts(tmp_path: Path, monkeypatch):
    # Exercise order mechanics with the small synthetic market.
    monkeypatch.setattr("poe2_quant.advisor.MIN_PROFIT_E", 1)
    db_path = tmp_path / "round.sqlite3"
    _seed_market(db_path, n_hours=14)
    cat = _make_catalog()
    t0 = 1797800000

    # 1. Start round with 300 E
    code, st = dispatch_api(
        "POST",
        "/api/round/start",
        {},
        {"league": "TestLeague", "d": 0, "c": 0, "e": 300},
        db_path,
        cat,
        now_ts=t0,
    )
    assert code == 200
    assert st["active_round"] is not None
    assert st["summary"]["avail_wallet"] == {"d": 0, "c": 0, "e": 300}
    assert len(st["recommendations"]) >= 1
    assert len({(r["pay_currency_key"], r["item_id"]) for r in st["recommendations"]}) == len(st["recommendations"])
    rec = st["recommendations"][0]
    # This fixture has insufficient volume for a profitable dust trade.
    assert all(r["item_id"] != "dust_item" for r in st["recommendations"])

    # 2. Place leg-1 buy order -> wallet deducts pay_qty
    code, st2 = dispatch_api(
        "POST",
        "/api/round/order/place",
        {},
        {
            "league": "TestLeague",
            "strategy": rec["strategy"],
            "pay_currency_id": rec["pay_currency_id"],
            "pay_qty": rec["pay_qty"],
            "recv_currency_id": rec["recv_currency_id"],
            "recv_qty_min": rec["recv_qty_min"],
            "recv_qty_max": rec["recv_qty_max"],
            "target_sell_currency_id": rec["target_sell_currency_id"],
            "target_sell_price_lo": rec["target_sell_price_lo"],
            "target_sell_price_hi": rec["target_sell_price_hi"],
            "est_profit_e_min": rec["est_profit_e_min"],
            "est_profit_e_max": rec["est_profit_e_max"],
            "gold_weight": rec["gold_weight"],
            "est_wait_minutes": 25,
            "entry_cost_e": rec["entry_cost_e"],
            "buy_price_lo": rec["buy_price_lo"],
            "buy_price_hi": rec["buy_price_hi"],
        },
        db_path,
        cat,
        now_ts=t0 + 60,
    )
    assert code == 200
    assert st2["summary"]["avail_wallet"]["e"] == 300 - rec["pay_qty"]
    assert st2["summary"]["locked_wallet"]["e"] == rec["pay_qty"]
    leg1_id = st2["active_orders"][0]["id"]

    # 3. Check stale alert triggers after waiting > 45 min
    code, st_stale = dispatch_api(
        "GET",
        "/api/round/current",
        {"league": ["TestLeague"]},
        None,
        db_path,
        cat,
        now_ts=t0 + 60 + 3600,
    )
    assert code == 200
    assert st_stale["active_orders"][0]["advice_code"] == "cancel_stale"

    # 4. Fill leg-1 -> creates leg-2 holding order using conservative lower-bound quantity
    code, st3 = dispatch_api(
        "POST",
        "/api/round/order/act",
        {},
        {"order_id": leg1_id, "action": "fill"},
        db_path,
        cat,
        now_ts=t0 + 180,
    )
    assert code == 200
    assert len(st3["active_orders"]) == 1
    leg2 = st3["active_orders"][0]
    assert leg2["leg"] == 2
    assert leg2["status"] == "holding"
    assert leg2["pay_qty"] == rec["recv_qty_min"]
    leg2_id = leg2["id"]
    avail_e_before_sell = st3["summary"]["avail_wallet"]["e"]

    # 5. Place leg-2 sell order, then CANCEL leg-2 -> MUST return to 'holding', NOT refund E!
    code, st4 = dispatch_api(
        "POST",
        "/api/round/order/act",
        {},
        {"order_id": leg2_id, "action": "place_sell"},
        db_path,
        cat,
        now_ts=t0 + 240,
    )
    assert code == 200
    assert st4["active_orders"][0]["status"] == "placed"
    gold_after_place_sell = st4["active_orders"][0]["gold_min"]
    assert gold_after_place_sell > 0

    code, st5 = dispatch_api(
        "POST",
        "/api/round/order/act",
        {},
        {"order_id": leg2_id, "action": "cancel"},
        db_path,
        cat,
        now_ts=t0 + 300,
    )
    assert code == 200
    assert st5["active_orders"][0]["status"] == "holding"
    assert st5["summary"]["avail_wallet"]["e"] == avail_e_before_sell
    # Sunk gold from the cancelled sell leg is retained.
    assert st5["active_orders"][0]["gold_min"] == gold_after_place_sell

    # 6. Fill leg-2 directly from holding -> credits conservative lower bound back to wallet and records bonus range
    code, st6 = dispatch_api(
        "POST",
        "/api/round/order/act",
        {},
        {"order_id": leg2_id, "action": "fill"},
        db_path,
        cat,
        now_ts=t0 + 600,
    )
    assert code == 200
    assert st6["active_orders"] == []
    assert st6["summary"]["avail_wallet"]["e"] > avail_e_before_sell
    assert st6["summary"]["net_profit_e_max"] >= st6["summary"]["net_profit_e_min"]

    # 7. End round with optional actual wallet reconciliation
    code, st7 = dispatch_api(
        "POST",
        "/api/round/end",
        {},
        {"league": "TestLeague", "actual_d": 0, "actual_c": 0, "actual_e": 325},
        db_path,
        cat,
        now_ts=t0 + 900,
    )
    assert code == 200
    assert st7["active_round"] is None
    assert len(st7["past_rounds"]) == 1
    end_sum = st7["ended_round"]["end_summary"]
    assert end_sum["actual_net_profit_e"] == 25.0
    assert end_sum["filled_legs"] == 2


def test_drifted_price_triggers_cancel_drifted_alert(tmp_path: Path):
    db_path = tmp_path / "drift.sqlite3"
    hours = _seed_market(db_path, n_hours=12)
    cat = _make_catalog()
    conn = storage.connect(db_path)
    bars = storage.load_league_bars(conn, "TestLeague")
    conn.close()
    rates_info = resolve_core_rates_e(bars, cat)

    # Pretend user placed a buy order far below latest market price (~32 E)
    order = {
        "id": 1,
        "leg": 1,
        "status": "placed",
        "pay_currency_id": BASE_CURRENCIES["exalted"],
        "pay_qty": 100,
        "recv_currency_id": "good_core",
        "recv_qty_min": 4,
        "recv_qty_max": 5,
        "ref_price_lo": 18.0,
        "ref_price_hi": 21.0,
        "est_wait_minutes": 60.0,
        "created_at": hours[-1],
        "updated_at": hours[-1],
    }
    diag = diagnose_and_refresh_orders([order], bars, hours, cat, rates_info, now_ts=hours[-1] + 600)[0]
    assert diag["advice_code"] == "wait"
    diag = diagnose_and_refresh_orders([order], bars, hours, cat, rates_info, now_ts=hours[-1] + 3600)[0]
    assert diag["advice_code"] == "cancel_drifted"
    order["updated_at"] = hours[-1] + 3600
    diag = diagnose_and_refresh_orders([order], bars, hours, cat, rates_info, now_ts=hours[-1] + 3700)[0]
    assert diag["advice_code"] == "wait"


def test_resolve_latest_league_skips_standard_hc_ea_and_private(tmp_path: Path):
    db_path = tmp_path / "leagues.sqlite3"
    conn = storage.connect(db_path)
    ts = 1797800000
    markets = []
    # Standard / EA / HC / private have more or fewer pairs; flagship challenge league must win.
    for lg, cnt in [
        ("Standard", 12),
        ("Early Access", 10),
        ("HC Conquerors of Wraeclast", 8),
        ("SSF Conquerors of Wraeclast", 7),
        ("my league (PL99999)", 9),
        ("Conquerors of Wraeclast", 5),
    ]:
        for i in range(cnt):
            markets.append(
                {
                    "league": lg,
                    "market_pair": [f"item_{i}", BASE_CURRENCIES["exalted"]],
                    "volume_traded": {f"item_{i}": 10, BASE_CURRENCIES["exalted"]: 100},
                    "lowest_stock": {f"item_{i}": 20, BASE_CURRENCIES["exalted"]: 200},
                    "highest_stock": {f"item_{i}": 30, BASE_CURRENCIES["exalted"]: 300},
                    "lowest_ratio": {f"item_{i}": 1, BASE_CURRENCIES["exalted"]: 10},
                    "highest_ratio": {f"item_{i}": 1, BASE_CURRENCIES["exalted"]: 10},
                }
            )
    storage.save_snapshot(conn, ts, ts + 3600, markets, fetched_at=ts + 300)
    assert storage.resolve_latest_league(conn) == "Conquerors of Wraeclast"
    conn.close()


def test_round_api_works_without_league_param_and_hits_cache(tmp_path: Path, monkeypatch):
    # Exercise order mechanics with the small synthetic market.
    monkeypatch.setattr("poe2_quant.advisor.MIN_PROFIT_E", 1)
    import time

    db_path = tmp_path / "cached.sqlite3"
    _seed_market(db_path, n_hours=14)
    cat = _make_catalog()

    # No league param at all -> auto-resolves flagship league
    code, st = dispatch_api("POST", "/api/round/start", {}, {"d": 0, "c": 0, "e": 300}, db_path, cat)
    assert code == 200 and st["league"] == "TestLeague"
    rec = st["recommendations"][0]

    # Warmed cache makes subsequent current / place calls very fast (< 50 ms)
    t0 = time.perf_counter()
    code, _ = dispatch_api("GET", "/api/round/current", {}, None, db_path, cat)
    t_cur = (time.perf_counter() - t0) * 1000.0
    assert code == 200

    t1 = time.perf_counter()
    code, st2 = dispatch_api(
        "POST",
        "/api/round/order/place",
        {},
        {
            "strategy": rec["strategy"],
            "pay_currency_id": rec["pay_currency_id"],
            "pay_qty": rec["pay_qty"],
            "recv_currency_id": rec["recv_currency_id"],
            "recv_qty_min": rec["recv_qty_min"],
            "recv_qty_max": rec["recv_qty_max"],
            "target_sell_currency_id": rec["target_sell_currency_id"],
            "target_sell_price_lo": rec["target_sell_price_lo"],
            "target_sell_price_hi": rec["target_sell_price_hi"],
            "est_profit_e_min": rec["est_profit_e_min"],
            "est_profit_e_max": rec["est_profit_e_max"],
            "gold_weight": rec["gold_weight"],
            "est_wait_minutes": rec["est_wait_minutes"],
            "entry_cost_e": rec["entry_cost_e"],
            "buy_price_lo": rec["buy_price_lo"],
            "buy_price_hi": rec["buy_price_hi"],
        },
        db_path,
        cat,
    )
    t_place = (time.perf_counter() - t1) * 1000.0
    assert code == 200 and len(st2["active_orders"]) == 1
    assert t_cur < 50.0, f"GET /api/round/current too slow: {t_cur:.1f}ms"
    assert t_place < 50.0, f"POST /api/round/order/place too slow: {t_place:.1f}ms"


def test_large_wallet_uses_dynamic_size_without_gold_cap(tmp_path: Path, monkeypatch):
    # Exercise order mechanics with the small synthetic market.
    monkeypatch.setattr("poe2_quant.advisor.MIN_PROFIT_E", 1)
    db_path = tmp_path / "large.sqlite3"
    hours = _seed_market(db_path, n_hours=14)
    # Add a second oscillating item priced in Divine so D + E diversification is exercised.
    div = BASE_CURRENCIES["divine"]
    conn = storage.connect(db_path)
    for i, ts in enumerate(hours):
        px_d = 3 + (i % 3)  # oscillates 3..5 D
        conn.execute(
            """
            INSERT OR REPLACE INTO market_bars VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (ts, "TestLeague", "good_div_item", div, 100, 100 * px_d, 200, 400, 300, 600, 1, px_d, 1, px_d + 1),
        )
    conn.commit()
    cat = _make_catalog()
    cat._items["good_div_item"] = cat._build_meta(
        "good_div_item",
        {"item_id": "good_div_item", "name_en": "Div Core", "name_sc": "神圣核心", "name_tc": "神聖核心", "category_id": "Currency", "gold_fee": 400000, "fee_known": True},
    )
    bars = storage.load_league_bars(conn, "TestLeague")
    conn.close()

    # High fees must not suppress a profitable trade.
    recs = recommend_for_round(bars, hours, cat, {"divine": 888, "chaos": 100, "exalted": 2000}, [], max_items=5)
    assert recs
    for r in recs:
        assert r["pay_qty"] <= {"divine":355, "chaos":40, "exalted":800}[r["pay_currency_key"]]
    assert any(r["entry_cost_e"] > 6500 and r["gold_max"] > 120000 for r in recs)
    used_keys = {r["pay_currency_key"] for r in recs}
    assert {"divine", "exalted"}.issubset(used_keys)


def test_cancel_cooldown_slots_full_and_clear_history(tmp_path: Path, monkeypatch):
    # Exercise order mechanics with the small synthetic market.
    monkeypatch.setattr("poe2_quant.advisor.MIN_PROFIT_E", 1)
    db_path = tmp_path / "stateful.sqlite3"
    hours = _seed_market(db_path, n_hours=14)
    cat = _make_catalog()
    t0 = 1797800000

    # Round 1: start -> end -> should sit in past_rounds
    code, _ = dispatch_api("POST", "/api/round/start", {}, {"d": 0, "c": 0, "e": 300}, db_path, cat, now_ts=t0)
    assert code == 200
    code, st_ended = dispatch_api("POST", "/api/round/end", {}, {}, db_path, cat, now_ts=t0 + 60)
    assert code == 200 and len(st_ended["past_rounds"]) == 1

    # Round 2 (active): place order -> cancel -> item enters cooldown and is NOT immediately re-recommended
    code, st2 = dispatch_api("POST", "/api/round/start", {}, {"d": 0, "c": 0, "e": 300}, db_path, cat, now_ts=t0 + 120)
    assert code == 200 and st2["recommendations"]
    rec = st2["recommendations"][0]
    code, st_placed = dispatch_api(
        "POST",
        "/api/round/order/place",
        {},
        {
            "strategy": rec["strategy"],
            "pay_currency_id": rec["pay_currency_id"],
            "pay_qty": rec["pay_qty"],
            "recv_currency_id": rec["recv_currency_id"],
            "recv_qty_min": rec["recv_qty_min"],
            "recv_qty_max": rec["recv_qty_max"],
            "target_sell_currency_id": rec["target_sell_currency_id"],
            "target_sell_price_lo": rec["target_sell_price_lo"],
            "target_sell_price_hi": rec["target_sell_price_hi"],
            "est_profit_e_min": rec["est_profit_e_min"],
            "est_profit_e_max": rec["est_profit_e_max"],
            "gold_weight": rec["gold_weight"],
            "est_wait_minutes": 30,
            "entry_cost_e": rec["entry_cost_e"],
            "buy_price_lo": rec["buy_price_lo"],
            "buy_price_hi": rec["buy_price_hi"],
        },
        db_path,
        cat,
        now_ts=t0 + 130,
    )
    oid = st_placed["active_orders"][0]["id"]
    code, st_after_cancel = dispatch_api(
        "POST", "/api/round/order/act", {}, {"order_id": oid, "action": "cancel"}, db_path, cat, now_ts=t0 + 160
    )
    assert code == 200
    assert all(r["item_id"] != rec["item_id"] for r in st_after_cancel["recommendations"])

    # At capacity ideas remain visible after cooldown expires.
    conn = storage.connect(db_path)
    rid = st_after_cancel["active_round"]["id"]
    for i in range(10):
        storage.insert_order(
            conn,
            {
                "round_id": rid,
                "leg": 1,
                "strategy": "interval_flip",
                "status": "placed",
                "pay_currency_id": BASE_CURRENCIES["exalted"],
                "pay_qty": 10,
                "recv_currency_id": f"dummy_{i}",
                "recv_qty_min": 1,
                "recv_qty_max": 1,
                "created_at": t0 + 200,
                "updated_at": t0 + 200,
            },
        )
    conn.close()
    code, st_full = dispatch_api("GET", "/api/round/current", {}, None, db_path, cat, now_ts=t0 + 3600)
    assert code == 200
    assert st_full["recommendations"]
    assert len(st_full["active_orders"]) == 10
    code, error = dispatch_api("POST", "/api/round/order/place", {}, rec, db_path, cat, now_ts=t0+3601)
    assert code == 409

    # Clear history removes ended round #1 while leaving active round #2 untouched
    code, st_cleared = dispatch_api("POST", "/api/round/history/clear", {}, {}, db_path, cat, now_ts=t0 + 220)
    assert code == 200
    assert st_cleared["cleared_rounds"] == 1
    assert st_cleared["past_rounds"] == []
    assert st_cleared["active_round"] is not None
    assert st_cleared["active_round"]["id"] == rid





def test_partial_buy_and_split_sale_across_currencies(tmp_path: Path):
    db = tmp_path / "partial.sqlite3"
    _seed_market(db)
    cat = _make_catalog()
    ids = BASE_CURRENCIES

    def post(path, **fields):
        code, result = dispatch_api("POST", "/api/round/" + path, {},
                                    dict(league="TestLeague", **fields), db, cat, now_ts=1797800000)
        assert code == 200, result
        return result

    def execute(state, action, paid, received, key):
        o = state["active_orders"][0]
        return post("order/act", action=action, order_id=o["id"], expected_qty=o["pay_qty"],
                    expected_status=o["status"], actual_pay=paid, actual_recv=received,
                    sell_currency_id=ids[key])

    post("start", e=300)
    state = post("order/place", pay_currency_id=ids["exalted"], pay_qty=200,
                 recv_currency_id="good_core", recv_qty_min=10, recv_qty_max=10,
                 target_sell_currency_id=ids["divine"])
    state = execute(state, "fill", 80, 4, "exalted")
    assert state["active_round"]["avail_e"] == 220
    assert state["active_orders"][0]["pay_qty"] == 4
    state = execute(state, "place_sell", 4, 12, "chaos")
    assert state["active_orders"][0]["recv_currency_id"] == ids["chaos"]
    state = execute(state, "fill", 1, 3, "chaos")
    assert state["active_orders"][0]["pay_qty"] == 3
    assert state["active_orders"][0]["entry_cost_e"] == 60
    state = execute(state, "fill", 3, 99, "exalted")
    assert not state["active_orders"]
    assert state["summary"]["avail_wallet"] == {"d": 0, "c": 3, "e": 319}
