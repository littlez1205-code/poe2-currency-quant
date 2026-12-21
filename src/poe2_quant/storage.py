"""SQLite (WAL) storage for PoE 2 Currency Exchange hourly snapshots."""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "quant.sqlite3"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS snapshots (
    hour_ts INTEGER PRIMARY KEY,
    next_change_id INTEGER NOT NULL,
    fetched_at INTEGER NOT NULL,
    market_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS market_bars (
    hour_ts INTEGER NOT NULL,
    league TEXT NOT NULL,
    item_a TEXT NOT NULL,
    item_b TEXT NOT NULL,
    vol_a INTEGER NOT NULL,
    vol_b INTEGER NOT NULL,
    low_stock_a INTEGER NOT NULL,
    low_stock_b INTEGER NOT NULL,
    high_stock_a INTEGER NOT NULL,
    high_stock_b INTEGER NOT NULL,
    low_ratio_a INTEGER NOT NULL,
    low_ratio_b INTEGER NOT NULL,
    high_ratio_a INTEGER NOT NULL,
    high_ratio_b INTEGER NOT NULL,
    PRIMARY KEY (hour_ts, league, item_a, item_b)
);

CREATE INDEX IF NOT EXISTS idx_market_bars_league_hour
    ON market_bars(league, hour_ts);

CREATE TABLE IF NOT EXISTS trading_rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    league TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    started_at INTEGER NOT NULL,
    ended_at INTEGER,
    start_d INTEGER NOT NULL DEFAULT 0,
    start_c INTEGER NOT NULL DEFAULT 0,
    start_e INTEGER NOT NULL DEFAULT 0,
    avail_d INTEGER NOT NULL DEFAULT 0,
    avail_c INTEGER NOT NULL DEFAULT 0,
    avail_e INTEGER NOT NULL DEFAULT 0,
    realized_bonus_d INTEGER NOT NULL DEFAULT 0,
    realized_bonus_c INTEGER NOT NULL DEFAULT 0,
    realized_bonus_e INTEGER NOT NULL DEFAULT 0,
    start_rates_json TEXT NOT NULL DEFAULT '{}',
    end_summary_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_trading_rounds_league_status
    ON trading_rounds(league, status, id DESC);

CREATE TABLE IF NOT EXISTS round_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id INTEGER NOT NULL,
    parent_order_id INTEGER,
    leg INTEGER NOT NULL DEFAULT 1,
    strategy TEXT NOT NULL,
    status TEXT NOT NULL,
    pay_currency_id TEXT NOT NULL,
    pay_qty INTEGER NOT NULL,
    bonus_pay_qty INTEGER NOT NULL DEFAULT 0,
    recv_currency_id TEXT NOT NULL,
    recv_qty_min INTEGER NOT NULL,
    recv_qty_max INTEGER NOT NULL,
    target_sell_currency_id TEXT,
    target_sell_price_lo REAL,
    target_sell_price_hi REAL,
    est_profit_e_min REAL NOT NULL DEFAULT 0,
    est_profit_e_max REAL NOT NULL DEFAULT 0,
    gold_min INTEGER NOT NULL DEFAULT 0,
    gold_max INTEGER NOT NULL DEFAULT 0,
    gold_weight REAL NOT NULL DEFAULT 0,
    est_wait_minutes REAL NOT NULL DEFAULT 30,
    entry_cost_e REAL NOT NULL DEFAULT 0,
    ref_price_lo REAL,
    ref_price_hi REAL,
    invalidation_text TEXT NOT NULL DEFAULT '',
    rationale_text TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    closed_at INTEGER,
    FOREIGN KEY (round_id) REFERENCES trading_rounds(id)
);

CREATE INDEX IF NOT EXISTS idx_round_orders_round
    ON round_orders(round_id, id DESC);
"""


@dataclass(frozen=True)
class RawBar:
    hour_ts: int
    league: str
    item_a: str
    item_b: str
    vol_a: int
    vol_b: int
    low_stock_a: int
    low_stock_b: int
    high_stock_a: int
    high_stock_b: int
    low_ratio_a: int
    low_ratio_b: int
    high_ratio_a: int
    high_ratio_b: int


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    target = Path(db_path or DEFAULT_DB_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(SCHEMA_SQL)
    return conn


def get_synced_hours(conn: sqlite3.Connection) -> set[int]:
    rows = conn.execute("SELECT hour_ts FROM snapshots").fetchall()
    return {int(r[0]) for r in rows}


def save_snapshot(
    conn: sqlite3.Connection,
    hour_ts: int,
    next_change_id: int,
    markets: Iterable[dict[str, Any]],
    fetched_at: int | None = None,
) -> int:
    rows_to_insert = []
    for m in markets:
        pair = m.get("market_pair") or []
        if len(pair) != 2:
            continue
        a, b = str(pair[0]), str(pair[1])
        league = str(m.get("league") or "")
        if not league or not a or not b:
            continue
        vt = m.get("volume_traded") or {}
        ls = m.get("lowest_stock") or {}
        hs = m.get("highest_stock") or {}
        lr = m.get("lowest_ratio") or {}
        hr = m.get("highest_ratio") or {}
        rows_to_insert.append(
            (
                int(hour_ts),
                league,
                a,
                b,
                int(vt.get(a) or 0),
                int(vt.get(b) or 0),
                int(ls.get(a) or 0),
                int(ls.get(b) or 0),
                int(hs.get(a) or 0),
                int(hs.get(b) or 0),
                int(lr.get(a) or 0),
                int(lr.get(b) or 0),
                int(hr.get(a) or 0),
                int(hr.get(b) or 0),
            )
        )
    ts_now = int(fetched_at if fetched_at is not None else time.time())
    with conn:
        conn.executemany(
            """
            INSERT OR REPLACE INTO market_bars (
                hour_ts, league, item_a, item_b,
                vol_a, vol_b,
                low_stock_a, low_stock_b,
                high_stock_a, high_stock_b,
                low_ratio_a, low_ratio_b,
                high_ratio_a, high_ratio_b
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows_to_insert,
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO snapshots (hour_ts, next_change_id, fetched_at, market_count)
            VALUES (?, ?, ?, ?)
            """,
            (int(hour_ts), int(next_change_id), ts_now, len(rows_to_insert)),
        )
    return len(rows_to_insert)


def list_leagues(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    row = conn.execute("SELECT MAX(hour_ts) FROM snapshots").fetchone()
    if not row or row[0] is None:
        return []
    latest_ts = int(row[0])
    rows = conn.execute(
        """
        SELECT league, COUNT(*) AS pair_count
        FROM market_bars
        WHERE hour_ts = ?
        GROUP BY league
        ORDER BY pair_count DESC, league ASC
        """,
        (latest_ts,),
    ).fetchall()
    return [{"league": str(r["league"]), "pair_count": int(r["pair_count"])} for r in rows]


_PERMANENT_LEAGUES = {"Standard", "Hardcore", "Early Access", "Hardcore Early Access"}


def resolve_latest_league(conn: sqlite3.Connection) -> str:
    """Return the active flagship challenge league (excluding Standard/EA/HC/SSF/private)."""
    leagues = list_leagues(conn)
    if not leagues:
        return "Conquerors of Wraeclast"
    for item in leagues:
        name = item["league"]
        if name in _PERMANENT_LEAGUES:
            continue
        if name.startswith("HC ") or name.startswith("SSF ") or name.startswith("Hardcore "):
            continue
        if "(PL" in name:
            continue
        return name
    return leagues[0]["league"]


def load_core_league_bars(
    conn: sqlite3.Connection,
    league: str,
    core_ids: Iterable[str],
    start_ts: int | None = None,
    end_ts: int | None = None,
) -> list[RawBar]:
    """Load only traded bars touching core quote currencies (D/C/E) to speed up snapshot builds."""
    cids = list(core_ids)
    if not cids:
        return []
    placeholders = ",".join("?" for _ in cids)
    clauses = [
        "league = ?",
        "vol_a > 0 AND vol_b > 0",
        f"(item_a IN ({placeholders}) OR item_b IN ({placeholders}))",
    ]
    params: list[Any] = [league, *cids, *cids]
    if start_ts is not None:
        clauses.append("hour_ts >= ?")
        params.append(int(start_ts))
    if end_ts is not None:
        clauses.append("hour_ts <= ?")
        params.append(int(end_ts))
    sql = f"""
        SELECT hour_ts, league, item_a, item_b,
               vol_a, vol_b, low_stock_a, low_stock_b,
               high_stock_a, high_stock_b,
               low_ratio_a, low_ratio_b, high_ratio_a, high_ratio_b
        FROM market_bars
        WHERE {' AND '.join(clauses)}
        ORDER BY hour_ts ASC
    """
    return [
        RawBar(
            hour_ts=int(r["hour_ts"]),
            league=str(r["league"]),
            item_a=str(r["item_a"]),
            item_b=str(r["item_b"]),
            vol_a=int(r["vol_a"]),
            vol_b=int(r["vol_b"]),
            low_stock_a=int(r["low_stock_a"]),
            low_stock_b=int(r["low_stock_b"]),
            high_stock_a=int(r["high_stock_a"]),
            high_stock_b=int(r["high_stock_b"]),
            low_ratio_a=int(r["low_ratio_a"]),
            low_ratio_b=int(r["low_ratio_b"]),
            high_ratio_a=int(r["high_ratio_a"]),
            high_ratio_b=int(r["high_ratio_b"]),
        )
        for r in conn.execute(sql, params).fetchall()
    ]


def synced_hours_range(conn: sqlite3.Connection, league: str | None = None) -> dict[str, Any]:
    if league:
        row = conn.execute(
            """
            SELECT COUNT(DISTINCT hour_ts) AS cnt, MIN(hour_ts) AS min_ts, MAX(hour_ts) AS max_ts
            FROM market_bars
            WHERE league = ?
            """,
            (league,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt, MIN(hour_ts) AS min_ts, MAX(hour_ts) AS max_ts FROM snapshots"
        ).fetchone()
    cnt = int(row["cnt"] or 0)
    min_ts = int(row["min_ts"]) if row["min_ts"] is not None else None
    max_ts = int(row["max_ts"]) if row["max_ts"] is not None else None
    return {"hours_count": cnt, "min_hour_ts": min_ts, "max_hour_ts": max_ts}


def list_league_hours(conn: sqlite3.Connection, league: str) -> list[int]:
    rows = conn.execute(
        "SELECT DISTINCT hour_ts FROM market_bars WHERE league = ? ORDER BY hour_ts ASC",
        (league,),
    ).fetchall()
    return [int(r[0]) for r in rows]


def load_league_bars(
    conn: sqlite3.Connection,
    league: str,
    start_ts: int | None = None,
    end_ts: int | None = None,
) -> list[RawBar]:
    clauses = ["league = ?"]
    params: list[Any] = [league]
    if start_ts is not None:
        clauses.append("hour_ts >= ?")
        params.append(int(start_ts))
    if end_ts is not None:
        clauses.append("hour_ts <= ?")
        params.append(int(end_ts))
    sql = f"""
        SELECT hour_ts, league, item_a, item_b,
               vol_a, vol_b, low_stock_a, low_stock_b,
               high_stock_a, high_stock_b,
               low_ratio_a, low_ratio_b, high_ratio_a, high_ratio_b
        FROM market_bars
        WHERE {' AND '.join(clauses)}
        ORDER BY hour_ts ASC
    """
    return [
        RawBar(
            hour_ts=int(r["hour_ts"]),
            league=str(r["league"]),
            item_a=str(r["item_a"]),
            item_b=str(r["item_b"]),
            vol_a=int(r["vol_a"]),
            vol_b=int(r["vol_b"]),
            low_stock_a=int(r["low_stock_a"]),
            low_stock_b=int(r["low_stock_b"]),
            high_stock_a=int(r["high_stock_a"]),
            high_stock_b=int(r["high_stock_b"]),
            low_ratio_a=int(r["low_ratio_a"]),
            low_ratio_b=int(r["low_ratio_b"]),
            high_ratio_a=int(r["high_ratio_a"]),
            high_ratio_b=int(r["high_ratio_b"]),
        )
        for r in conn.execute(sql, params).fetchall()
    ]


def load_pair_history(
    conn: sqlite3.Connection,
    league: str,
    item_x: str,
    item_q: str,
    limit_hours: int = 72,
) -> list[RawBar]:
    row = conn.execute(
        "SELECT MAX(hour_ts) FROM market_bars WHERE league = ?",
        (league,),
    ).fetchone()
    if not row or row[0] is None:
        return []
    end_ts = int(row[0])
    start_ts = end_ts - max(1, int(limit_hours) - 1) * 3600
    sql = """
        SELECT hour_ts, league, item_a, item_b,
               vol_a, vol_b, low_stock_a, low_stock_b,
               high_stock_a, high_stock_b,
               low_ratio_a, low_ratio_b, high_ratio_a, high_ratio_b
        FROM market_bars
        WHERE league = ?
          AND hour_ts >= ?
          AND ((item_a = ? AND item_b = ?) OR (item_a = ? AND item_b = ?))
        ORDER BY hour_ts ASC
    """
    return [
        RawBar(
            hour_ts=int(r["hour_ts"]),
            league=str(r["league"]),
            item_a=str(r["item_a"]),
            item_b=str(r["item_b"]),
            vol_a=int(r["vol_a"]),
            vol_b=int(r["vol_b"]),
            low_stock_a=int(r["low_stock_a"]),
            low_stock_b=int(r["low_stock_b"]),
            high_stock_a=int(r["high_stock_a"]),
            high_stock_b=int(r["high_stock_b"]),
            low_ratio_a=int(r["low_ratio_a"]),
            low_ratio_b=int(r["low_ratio_b"]),
            high_ratio_a=int(r["high_ratio_a"]),
            high_ratio_b=int(r["high_ratio_b"]),
        )
        for r in conn.execute(sql, (league, start_ts, item_x, item_q, item_q, item_x)).fetchall()
    ]


# ---------------------------------------------------------------------------
# Passive trading rounds & orders CRUD
# ---------------------------------------------------------------------------

def _row_to_round(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    try:
        d["start_rates"] = json.loads(d.get("start_rates_json") or "{}")
    except ValueError:
        d["start_rates"] = {}
    raw_end = d.get("end_summary_json")
    if raw_end:
        try:
            d["end_summary"] = json.loads(raw_end)
        except ValueError:
            d["end_summary"] = None
    else:
        d["end_summary"] = None
    return d


def _row_to_order(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


def get_active_round(conn: sqlite3.Connection, league: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT * FROM trading_rounds
        WHERE league = ? AND status = 'active'
        ORDER BY id DESC
        LIMIT 1
        """,
        (league,),
    ).fetchone()
    return _row_to_round(row)


def list_past_rounds(
    conn: sqlite3.Connection,
    league: str,
    limit: int = 10,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT * FROM trading_rounds
        WHERE league = ? AND status = 'ended'
        ORDER BY id DESC
        LIMIT ?
        """,
        (league, max(1, int(limit))),
    ).fetchall()
    return [r for r in (_row_to_round(x) for x in rows) if r is not None]


def create_round(
    conn: sqlite3.Connection,
    league: str,
    start_d: int,
    start_c: int,
    start_e: int,
    start_rates: dict[str, float] | None = None,
    started_at: int | None = None,
) -> dict[str, Any]:
    now_ts = int(started_at if started_at is not None else time.time())
    sd = max(0, int(start_d))
    sc = max(0, int(start_c))
    se = max(0, int(start_e))
    with conn:
        cur = conn.execute(
            """
            INSERT INTO trading_rounds (
                league, status, started_at,
                start_d, start_c, start_e,
                avail_d, avail_c, avail_e,
                realized_bonus_d, realized_bonus_c, realized_bonus_e,
                start_rates_json
            ) VALUES (?, 'active', ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?)
            """,
            (league, now_ts, sd, sc, se, sd, sc, se, json.dumps(start_rates or {}, ensure_ascii=False)),
        )
        rid = int(cur.lastrowid)
    row = conn.execute("SELECT * FROM trading_rounds WHERE id = ?", (rid,)).fetchone()
    return _row_to_round(row)  # type: ignore[return-value]


def update_round_wallet(
    conn: sqlite3.Connection,
    round_id: int,
    avail_d: int | None = None,
    avail_c: int | None = None,
    avail_e: int | None = None,
    realized_bonus_d: int | None = None,
    realized_bonus_c: int | None = None,
    realized_bonus_e: int | None = None,
) -> dict[str, Any] | None:
    fields: list[str] = []
    params: list[Any] = []
    for col, val in (
        ("avail_d", avail_d),
        ("avail_c", avail_c),
        ("avail_e", avail_e),
        ("realized_bonus_d", realized_bonus_d),
        ("realized_bonus_c", realized_bonus_c),
        ("realized_bonus_e", realized_bonus_e),
    ):
        if val is not None:
            fields.append(f"{col} = ?")
            params.append(max(0, int(val)) if col.startswith("avail_") else int(val))
    if not fields:
        row = conn.execute("SELECT * FROM trading_rounds WHERE id = ?", (int(round_id),)).fetchone()
        return _row_to_round(row)
    params.append(int(round_id))
    with conn:
        conn.execute(f"UPDATE trading_rounds SET {', '.join(fields)} WHERE id = ?", params)
    row = conn.execute("SELECT * FROM trading_rounds WHERE id = ?", (int(round_id),)).fetchone()
    return _row_to_round(row)


def list_round_orders(conn: sqlite3.Connection, round_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM round_orders WHERE round_id = ? ORDER BY id DESC",
        (int(round_id),),
    ).fetchall()
    return [dict(r) for r in rows]


def get_order(conn: sqlite3.Connection, order_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM round_orders WHERE id = ?", (int(order_id),)).fetchone()
    return _row_to_order(row)


def insert_order(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    now_ts = int(data.get("created_at") if data.get("created_at") is not None else time.time())
    with conn:
        cur = conn.execute(
            """
            INSERT INTO round_orders (
                round_id, parent_order_id, leg, strategy, status,
                pay_currency_id, pay_qty, bonus_pay_qty,
                recv_currency_id, recv_qty_min, recv_qty_max,
                target_sell_currency_id, target_sell_price_lo, target_sell_price_hi,
                est_profit_e_min, est_profit_e_max,
                gold_min, gold_max, gold_weight, est_wait_minutes,
                entry_cost_e, ref_price_lo, ref_price_hi,
                invalidation_text, rationale_text,
                created_at, updated_at, closed_at
            ) VALUES (
                ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?,
                ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?,
                ?, ?, ?
            )
            """,
            (
                int(data["round_id"]),
                data.get("parent_order_id"),
                int(data.get("leg", 1)),
                str(data.get("strategy", "interval_flip")),
                str(data.get("status", "placed")),
                str(data["pay_currency_id"]),
                int(data["pay_qty"]),
                int(data.get("bonus_pay_qty", 0)),
                str(data["recv_currency_id"]),
                int(data["recv_qty_min"]),
                int(data["recv_qty_max"]),
                data.get("target_sell_currency_id"),
                data.get("target_sell_price_lo"),
                data.get("target_sell_price_hi"),
                float(data.get("est_profit_e_min", 0.0)),
                float(data.get("est_profit_e_max", 0.0)),
                int(data.get("gold_min", 0)),
                int(data.get("gold_max", 0)),
                float(data.get("gold_weight", 0.0)),
                float(data.get("est_wait_minutes", 30.0)),
                float(data.get("entry_cost_e", 0.0)),
                data.get("ref_price_lo"),
                data.get("ref_price_hi"),
                str(data.get("invalidation_text", "")),
                str(data.get("rationale_text", "")),
                now_ts,
                int(data.get("updated_at", now_ts)),
                data.get("closed_at"),
            ),
        )
        oid = int(cur.lastrowid)
    return get_order(conn, oid)  # type: ignore[return-value]


_ALLOWED_ORDER_COLS = {
    "status", "pay_qty", "bonus_pay_qty", "recv_currency_id", "recv_qty_min", "recv_qty_max",
    "target_sell_currency_id", "target_sell_price_lo", "target_sell_price_hi",
    "est_profit_e_min", "est_profit_e_max", "gold_min", "gold_max", "gold_weight",
    "est_wait_minutes", "entry_cost_e", "ref_price_lo", "ref_price_hi",
    "invalidation_text", "rationale_text", "updated_at", "closed_at",
}


def update_order(conn: sqlite3.Connection, order_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
    fields: list[str] = []
    params: list[Any] = []
    for k, v in updates.items():
        if k in _ALLOWED_ORDER_COLS:
            fields.append(f"{k} = ?")
            params.append(v)
    if "updated_at" not in updates:
        fields.append("updated_at = ?")
        params.append(int(time.time()))
    if not fields:
        return get_order(conn, order_id)
    params.append(int(order_id))
    with conn:
        conn.execute(f"UPDATE round_orders SET {', '.join(fields)} WHERE id = ?", params)
    return get_order(conn, order_id)


def finish_round(
    conn: sqlite3.Connection,
    round_id: int,
    end_summary: dict[str, Any],
    ended_at: int | None = None,
) -> dict[str, Any] | None:
    ts = int(ended_at if ended_at is not None else time.time())
    with conn:
        conn.execute(
            """
            UPDATE trading_rounds
            SET status = 'ended', ended_at = ?, end_summary_json = ?
            WHERE id = ?
            """,
            (ts, json.dumps(end_summary, ensure_ascii=False), int(round_id)),
        )
    row = conn.execute("SELECT * FROM trading_rounds WHERE id = ?", (int(round_id),)).fetchone()
    return _row_to_round(row)


def clear_past_rounds(conn: sqlite3.Connection, league: str) -> int:
    """Delete all ended rounds (and their orders) for the given league without touching active rounds."""
    with conn:
        rows = conn.execute(
            "SELECT id FROM trading_rounds WHERE league = ? AND status = 'ended'",
            (league,),
        ).fetchall()
        ids = [int(r[0]) for r in rows]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        conn.execute(f"DELETE FROM round_orders WHERE round_id IN ({placeholders})", ids)
        conn.execute(f"DELETE FROM trading_rounds WHERE id IN ({placeholders})", ids)
    return len(ids)
