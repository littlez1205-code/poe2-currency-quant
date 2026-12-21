from __future__ import annotations

from pathlib import Path

from poe2_quant import storage
from poe2_quant.backtest import run_walk_forward_backtest
from poe2_quant.metadata import BASE_CURRENCIES, MetadataCatalog
from poe2_quant.server import dispatch_api
from poe2_quant.strategies import rank_spread_pathways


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
                "safe_item": {"item_id": "safe_item", "name_en": "Safe Orb", "name_sc": "稳健球", "name_tc": "穩健球", "category_id": "Currency", "gold_fee": 50, "fee_known": True},
                "knife_item": {"item_id": "knife_item", "name_en": "Knife Orb", "name_sc": "接刀球", "name_tc": "接刀球", "category_id": "Currency", "gold_fee": 40, "fee_known": True},
            },
        }
    )


def _seed_bars(db_path: Path, n_hours: int = 16) -> list[int]:
    ex = BASE_CURRENCIES["exalted"]
    conn = storage.connect(db_path)
    hours = [1797700000 + i * 3600 for i in range(n_hours)]
    for i, ts in enumerate(hours):
        # safe_item: steady price ~10, high volume, strong two-sided stock, healthy spread 8..12
        safe_mkt = {
            "league": "TestLeague",
            "market_pair": ["safe_item", ex],
            "volume_traded": {"safe_item": 120, ex: 1200},
            "lowest_stock": {"safe_item": 500, ex: 4000},
            "highest_stock": {"safe_item": 800, ex: 6000},
            "lowest_ratio": {"safe_item": 1, ex: 12},
            "highest_ratio": {"safe_item": 1, ex: 8},
        }
        # knife_item: sharp downtrend, zero bid stock, sporadic low volume, wide illusory spread
        markets = [safe_mkt]
        if i % 2 == 0:
            px = max(2, 20 - i)
            markets.append(
                {
                    "league": "TestLeague",
                    "market_pair": ["knife_item", ex],
                    "volume_traded": {"knife_item": 3, ex: 3 * px},
                    "lowest_stock": {"knife_item": 40, ex: 0},
                    "highest_stock": {"knife_item": 60, ex: 0},
                    "lowest_ratio": {"knife_item": 1, ex: px + 6},
                    "highest_ratio": {"knife_item": 1, ex: max(1, px - 5)},
                }
            )
        storage.save_snapshot(conn, ts, ts + 3600, markets, fetched_at=ts + 300)
    conn.close()
    return hours


def test_balanced_scoring_penalizes_falling_knife_and_zero_bid_stock(tmp_path: Path):
    db_path = tmp_path / "test.sqlite3"
    hours = _seed_bars(db_path, n_hours=12)
    cat = _make_catalog()
    conn = storage.connect(db_path)
    bars = storage.load_league_bars(conn, "TestLeague")
    conn.close()

    rows = rank_spread_pathways(
        bars=bars,
        window_hours=hours,
        catalog=cat,
        base_currency_id=BASE_CURRENCIES["exalted"],
        gold_budget=50000,
        capital_budget=200.0,
        profile="balanced",
    )
    by_id = {r["item_id"]: r for r in rows}
    assert "safe_item" in by_id and "knife_item" in by_id
    assert by_id["safe_item"]["rank"] < by_id["knife_item"]["rank"]
    assert by_id["safe_item"]["score_safety"] > by_id["knife_item"]["score_safety"]
    assert "单边缺买盘" in by_id["knife_item"]["tags_warn"]
    assert "下跌接刀风险" in by_id["knife_item"]["tags_warn"]
    assert by_id["safe_item"]["is_pareto"] is True


def test_walk_forward_backtest_runs_without_lookahead(tmp_path: Path):
    db_path = tmp_path / "bt.sqlite3"
    hours = _seed_bars(db_path, n_hours=18)
    cat = _make_catalog()
    conn = storage.connect(db_path)
    bars = storage.load_league_bars(conn, "TestLeague")
    conn.close()

    res = run_walk_forward_backtest(
        bars=bars,
        hours=hours,
        catalog=cat,
        base_currency_id=BASE_CURRENCIES["exalted"],
        window=8,
        gold_budget=50000,
        capital_budget=200.0,
        profile="balanced",
        top_k=1,
    )
    assert res["ok"] is True
    assert res["eval_hours"] == 10
    assert res["strategy"]["orders_placed"] == 10
    assert res["strategy"]["total_gold_spent"] > 0
    assert len(res["strategy"]["series"]) == 10
    assert res["strategy"]["total_net_profit_base"] > res["naive_max_return"]["total_net_profit_base"]


def test_dispatch_api_routes_in_process(tmp_path: Path):
    db_path = tmp_path / "api.sqlite3"
    _seed_bars(db_path, n_hours=14)
    cat = _make_catalog()

    code, st = dispatch_api("GET", "/api/status", {}, None, db_path, cat)
    assert code == 200 and st["ok"] is True
    assert st["default_league"] == "TestLeague"

    code, rec = dispatch_api(
        "GET",
        "/api/recommendations",
        {"league": ["TestLeague"], "base": ["exalted"], "gold": ["50000"], "capital": ["200"], "window": ["12"]},
        None,
        db_path,
        cat,
    )
    assert code == 200
    assert rec["summary"]["spread_count"] == 2
    assert rec["spread_pathways"][0]["item_id"] == "safe_item"

    code, pair = dispatch_api(
        "GET",
        "/api/pair",
        {"league": ["TestLeague"], "item_id": ["safe_item"], "base": ["exalted"]},
        None,
        db_path,
        cat,
    )
    assert code == 200
    assert len(pair["series"]) == 14

    code, bt = dispatch_api(
        "GET",
        "/api/backtest",
        {"league": ["TestLeague"], "base": ["exalted"], "window": ["8"], "top_k": ["1"]},
        None,
        db_path,
        cat,
    )
    assert code == 200 and bt["ok"] is True

    code, missing = dispatch_api("GET", "/api/unknown", {}, None, db_path, cat)
    assert code == 404 and "error" in missing
