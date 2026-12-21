from __future__ import annotations

from poe2_quant.metadata import BASE_CURRENCIES, MetadataCatalog
from poe2_quant.pricing import orient_bar, resolve_hourly_prices
from poe2_quant.storage import RawBar
from poe2_quant.strategies import plan_integer_lot


def test_ratio_orientation_handles_ggg_inversion():
    ex = BASE_CURRENCIES["exalted"]
    item = "Metadata/Items/SoulCores/ThesisOfExperiments"
    # item_a=item, item_b=ex. Note GGG puts lower item_a/item_b ratio in lowest_ratio (1:58 -> 58 ex per item).
    bar = RawBar(
        hour_ts=1797811200,
        league="Conquerors of Wraeclast",
        item_a=item,
        item_b=ex,
        vol_a=4,
        vol_b=195,
        low_stock_a=16,
        low_stock_b=293,
        high_stock_a=20,
        high_stock_b=452,
        low_ratio_a=1,
        low_ratio_b=58,
        high_ratio_a=1,
        high_ratio_b=39,
    )
    ob = orient_bar(bar, item)
    assert ob is not None and ob.traded
    assert abs(ob.p_min - 39.0) < 1e-6
    assert abs(ob.p_vwap - 48.75) < 1e-6
    assert abs(ob.p_max - 58.0) < 1e-6
    assert 0 < ob.p_min <= ob.p_vwap <= ob.p_max


def test_reverse_orientation_also_keeps_price_bounds_ordered():
    ex = BASE_CURRENCIES["exalted"]
    div = BASE_CURRENCIES["divine"]
    bar = RawBar(
        hour_ts=1797811200,
        league="Conquerors of Wraeclast",
        item_a=ex,
        item_b=div,
        vol_a=2000,
        vol_b=20,
        low_stock_a=5000,
        low_stock_b=50,
        high_stock_a=8000,
        high_stock_b=80,
        low_ratio_a=90,
        low_ratio_b=1,
        high_ratio_a=110,
        high_ratio_b=1,
    )
    ob_div = orient_bar(bar, div)
    assert ob_div is not None
    assert abs(ob_div.p_min - 90.0) < 1e-6
    assert abs(ob_div.p_vwap - 100.0) < 1e-6
    assert abs(ob_div.p_max - 110.0) < 1e-6


def test_integer_lot_deducts_both_legs_gold_fees():
    lot = plan_integer_lot(
        p_buy=10.0,
        p_sell=12.0,
        g_item=100,
        g_base=120,
        gold_budget=50000,
        capital_budget=100.0,
        hourly_rate_x=200.0,
    )
    assert lot is not None
    q = lot["qty_item"]
    assert isinstance(q, int) and q >= 1
    assert isinstance(lot["base_in"], int) and isinstance(lot["base_out"], int)
    assert lot["base_out"] > lot["base_in"]
    assert lot["gold_leg1"] == q * 100
    assert lot["gold_leg2"] == lot["base_out"] * 120
    assert lot["gold_total"] == lot["gold_leg1"] + lot["gold_leg2"]
    assert lot["gold_total"] <= 50000
    assert lot["base_in"] <= 100


def test_bridge_currency_vwap_graph_prices_indirect_item():
    ex = BASE_CURRENCIES["exalted"]
    div = BASE_CURRENCIES["divine"]
    rare = "Metadata/Items/Currency/TestBridgeItem"
    bars = [
        RawBar(1000, "L", ex, div, 1000, 10, 100, 10, 200, 20, 95, 1, 105, 1),
        RawBar(1000, "L", rare, div, 2, 1, 10, 10, 20, 20, 2, 1, 2, 1),
    ]
    prices, _ = resolve_hourly_prices(bars, ex)
    assert prices[1000][ex] == 1.0
    assert abs(prices[1000][div] - 100.0) < 1e-6
    assert abs(prices[1000][rare] - 50.0) < 1e-6


def test_metadata_catalog_marks_unknown_fallback_fee_false():
    cat = MetadataCatalog.from_file()
    ex = cat.get(BASE_CURRENCIES["exalted"])
    assert ex.fee_known and ex.gold_fee == 120
    div = cat.get(BASE_CURRENCIES["divine"])
    assert div.fee_known and div.gold_fee == 800
    unknown = cat.get("Metadata/Items/Currency/ConquerorsReforgeVampireJewel")
    assert not unknown.fee_known and unknown.gold_fee == 0
