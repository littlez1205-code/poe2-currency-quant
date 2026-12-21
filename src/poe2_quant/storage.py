"""SQLite (WAL) storage for PoE 2 Currency Exchange hourly snapshots."""
from __future__ import annotations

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
