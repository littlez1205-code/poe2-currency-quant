"""Export a self-contained static bundle for GitHub Pages (zero-server deployment)."""
from __future__ import annotations

import json
import shutil
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import collector, storage
from .advisor import get_market_snapshot
from .metadata import MetadataCatalog
from .pricing import orient_bar

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _round_num(val: float | None, digits: int = 6) -> float | None:
    if val is None:
        return None
    return round(float(val), digits)


def export_static_site(
    out_dir: Path,
    db_path: Path | None = None,
    sync_hours_count: int = 0,
    history_hours: int = 72,
    window: int = 12,
) -> dict[str, Any]:
    """Build static HTML/CSS/JS + compact market JSON bundle ready for GitHub Pages."""
    resolved_db = Path(db_path or storage.DEFAULT_DB_PATH).resolve()
    resolved_out = Path(out_dir).resolve()
    catalog = MetadataCatalog.from_file()

    if sync_hours_count > 0:
        sync_res = collector.sync_hours(hours=sync_hours_count, db_path=resolved_db, max_workers=6)
        errs = sync_res.get("errors") or []
        if errs and sync_res.get("fetched", 0) == 0 and sync_res.get("already_synced", 0) == 0:
            raise RuntimeError(f"Failed syncing CDN snapshots: {'; '.join(errs[:3])}")

    conn = storage.connect(resolved_db)
    try:
        league = storage.resolve_latest_league(conn)
        snap = get_market_snapshot(conn, str(resolved_db), league, catalog, window=window)
        rates_info = snap["rates_info"]
        core_ids = rates_info["ids"]
        core_id_list = [core_ids["exalted"], core_ids["chaos"], core_ids["divine"]]
        all_hours = snap["all_hours"]
        rng = snap["range"]
        max_ts = rng.get("max_hour_ts")

        # Serialize bands_12 keyed by "item_id|quote_key"
        bands_json: dict[str, dict[str, Any]] = {}
        active_items: set[str] = set(core_id_list)
        active_pair_keys: set[tuple[str, str]] = set()
        for (item_id, quote_id), b in snap["bands_12"].items():
            q_key = catalog.base_key_for(quote_id)
            if q_key not in ("exalted", "chaos", "divine"):
                continue
            active_items.add(item_id)
            active_pair_keys.add((item_id, quote_id))
            bands_json[f"{item_id}|{q_key}"] = {
                "last_trade_hour": b["last_trade_hour"],
                "p_last": _round_num(b["p_last"]),
                "p_ref": _round_num(b["p_ref"]),
                "p20": _round_num(b["p20"]),
                "p50": _round_num(b["p50"]),
                "p80": _round_num(b["p80"]),
                "buy_lo": _round_num(b["buy_lo"]),
                "buy_hi": _round_num(b["buy_hi"]),
                "sell_lo": _round_num(b["sell_lo"]),
                "sell_hi": _round_num(b["sell_hi"]),
                "vwap_cv": _round_num(b["vwap_cv"], 4),
                "trend_pct": _round_num(b["trend_pct"], 2),
                "active_hours": int(b["active_hours"]),
                "window_hours": int(b["window_hours"]),
                "active_ratio": _round_num(b["active_ratio"], 4),
                "bid_support_ratio": _round_num(b["bid_support_ratio"], 4),
                "two_sided_ratio": _round_num(b["two_sided_ratio"], 4),
                "hourly_rate_x": _round_num(b["hourly_rate_x"], 3),
            }

        dips_json: list[dict[str, Any]] = []
        for sig in snap["dip_signals_24"]:
            active_items.add(sig["item_id"])
            active_pair_keys.add((sig["item_id"], sig["base_id"]))
            dips_json.append(
                {
                    "base_key": sig["base_key"],
                    "base_id": sig["base_id"],
                    "item_id": sig["item_id"],
                    "active_ratio": _round_num(sig["active_ratio"], 4),
                    "bid_support": _round_num(sig["bid_support"], 4),
                    "z_score": _round_num(sig["z_score"], 3),
                    "p_now": _round_num(sig["p_now"]),
                    "med_24": _round_num(sig["med_24"]),
                    "hourly_rate_x": _round_num(sig["hourly_rate_x"], 3),
                    "drift_6h": _round_num(sig["drift_6h"], 4),
                }
            )

        # Item metadata & fallback E price
        item_prices_e = rates_info["item_prices_e"]
        items_json: dict[str, dict[str, Any]] = {}
        for iid in sorted(active_items):
            m = catalog.get(iid)
            items_json[iid] = {
                "name_sc": m.name_sc,
                "name_en": m.name_en,
                "category_sc": m.category_sc,
                "gold_fee": int(m.gold_fee),
                "fee_known": bool(m.fee_known),
                "price_e": _round_num(item_prices_e.get(iid, 0.0), 4),
            }

        # Batch load 72h pair history for active pairs only -> compact arrays [ts, vwap, vol, has_bid]
        history_json: dict[str, list[list[Any]]] = defaultdict(list)
        if max_ts is not None and history_hours > 0 and active_pair_keys:
            start_ts = int(max_ts) - max(1, int(history_hours) - 1) * 3600
            raw_bars = storage.load_core_league_bars(conn, league, core_id_list, start_ts=start_ts, end_ts=int(max_ts))
            for b in raw_bars:
                for tgt, qid in ((b.item_a, b.item_b), (b.item_b, b.item_a)):
                    if (tgt, qid) not in active_pair_keys:
                        continue
                    ob = orient_bar(b, tgt)
                    if not ob or not ob.traded or ob.p_vwap is None:
                        continue
                    q_key = catalog.base_key_for(qid)
                    if q_key not in ("exalted", "chaos", "divine"):
                        continue
                    history_json[f"{tgt}|{q_key}"].append(
                        [int(ob.hour_ts), round(float(ob.p_vwap), 5), int(ob.vol_target), 1 if ob.high_stock_quote > 0 else 0]
                    )
            for k in history_json:
                history_json[k].sort(key=lambda row: row[0])
    finally:
        conn.close()

    data_dir = resolved_out / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # Copy static web assets
    for name in ("index.html", "styles.css", "engine.js", "currencies.js", "app.js"):
        src = STATIC_DIR / name
        if src.is_file():
            shutil.copy2(src, resolved_out / name)

    snapshot_payload = {
        "schema": 1,
        "generated_at": int(time.time()),
        "patch": catalog.patch,
        "league": league,
        "range": rng,
        "hours_count": len(all_hours),
        "latest_hour_ts": rates_info["latest_hour_ts"],
        "core_ids": core_ids,
        "rates_e": rates_info["by_key"],
        "bands_12": bands_json,
        "dip_signals_24": dips_json,
        "items": items_json,
    }

    snap_path = data_dir / "market_snapshot.json"
    (data_dir / "version.json").write_text(json.dumps(snapshot_payload["generated_at"]), encoding="utf-8")
    hist_path = data_dir / "pair_history.json"
    snap_path.write_text(json.dumps(snapshot_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    hist_path.write_text(json.dumps(dict(history_json), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # Add .nojekyll so GitHub Pages serves everything untouched
    (resolved_out / ".nojekyll").write_text("", encoding="utf-8")

    return {
        "out_dir": str(resolved_out),
        "league": league,
        "hours_count": len(all_hours),
        "bands_count": len(bands_json),
        "dips_count": len(dips_json),
        "items_count": len(items_json),
        "history_pairs_count": len(history_json),
        "snapshot_bytes": snap_path.stat().st_size,
        "history_bytes": hist_path.stat().st_size,
    }
