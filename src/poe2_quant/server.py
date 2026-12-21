"""Local HTTP JSON API server and static UI host for PoE 2 Currency Quant Workbench."""
from __future__ import annotations

import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import collector, storage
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
    leagues = storage.list_leagues(conn)
    return leagues[0]["league"] if leagues else "Conquerors of Wraeclast"


def _status_payload(db_path: Path, catalog: MetadataCatalog) -> dict[str, Any]:
    conn = storage.connect(db_path)
    try:
        leagues = storage.list_leagues(conn)
        default_league = leagues[0]["league"] if leagues else ""
        return {
            "ok": True,
            "patch": catalog.patch,
            "exchange_items_count": len(catalog.exchange_items()),
            "range": storage.synced_hours_range(conn),
            "leagues": leagues,
            "default_league": default_league,
            "base_currencies": catalog.base_currency_list(),
            "categories": catalog.category_list(),
            "profiles": list(PRESET_PROFILES.values()),
        }
    finally:
        conn.close()


def dispatch_api(
    method: str,
    path: str,
    query: dict[str, list[str]],
    body: dict[str, Any] | None,
    db_path: Path,
    catalog: MetadataCatalog,
) -> tuple[int, dict[str, Any]]:
    """Pure request dispatcher callable directly in unit tests without binding a socket."""
    method = method.upper()

    if method == "GET" and path == "/api/status":
        return 200, _status_payload(db_path, catalog)

    if method == "POST" and path == "/api/sync":
        hours = int((body or {}).get("hours") or 24)
        hours = max(1, min(168, hours))
        sync_res = collector.sync_hours(hours=hours, db_path=db_path)
        return 200, {"ok": True, "sync": sync_res, "status": _status_payload(db_path, catalog)}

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


def make_handler(db_path: Path, catalog: MetadataCatalog):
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
                    "GET", parsed.path, parse_qs(parsed.query), None, db_path, catalog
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
                "POST", parsed.path, parse_qs(parsed.query), body, db_path, catalog
            )
            self._send_json(status, payload)

    return WorkbenchHandler


def serve(host: str = "127.0.0.1", port: int = 8765, db_path: Path | None = None) -> None:
    resolved_db = Path(db_path or storage.DEFAULT_DB_PATH)
    catalog = MetadataCatalog.from_file()
    httpd = ThreadingHTTPServer((host, port), make_handler(resolved_db, catalog))
    print(f"PoE 2 Currency Quant Workbench listening on http://{host}:{port} (db={resolved_db}, patch={catalog.patch})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
