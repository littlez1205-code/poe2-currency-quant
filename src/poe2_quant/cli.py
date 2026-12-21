"""Command-line interface for poe2-currency-quant."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from . import collector, server, static_export, storage
from .backtest import run_walk_forward_backtest
from .metadata import MetadataCatalog
from .strategies import rank_spread_pathways, rank_triangular_pathways


def _fmt_ts(ts: int | None) -> str:
    if ts is None:
        return "无"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%m-%d %H:00Z")


def cmd_sync(args: argparse.Namespace) -> int:
    def _cb(ts: int, status: str, count: int) -> None:
        print(f"  [{_fmt_ts(ts)}] {status} ({count} markets)", flush=True)

    res = collector.sync_hours(hours=args.hours, db_path=args.db, max_workers=args.workers, progress_cb=_cb)
    rng = res["range"]
    print(
        f"Sync done: target={res['target_hours']} already={res['already_synced']} "
        f"fetched={res['fetched']} unsealed={res['skipped_unsealed']} errors={len(res['errors'])} "
        f"| db hours={rng['hours_count']} ({_fmt_ts(rng['min_hour_ts'])} .. {_fmt_ts(rng['max_hour_ts'])})"
    )
    if res["errors"]:
        for err in res["errors"][:5]:
            print("  ERROR:", err)
        return 1
    return 0


def cmd_rank(args: argparse.Namespace) -> int:
    catalog = MetadataCatalog.from_file()
    conn = storage.connect(args.db)
    try:
        leagues = storage.list_leagues(conn)
        league = args.league or (leagues[0]["league"] if leagues else "Conquerors of Wraeclast")
        base_id = catalog.resolve_base_id(args.base)
        hours = storage.list_league_hours(conn, league)
        window_hours = hours[-args.window:] if len(hours) >= args.window else hours
        bars = storage.load_league_bars(conn, league, window_hours[0], window_hours[-1]) if window_hours else []
    finally:
        conn.close()

    if not window_hours:
        print("No data in DB. Run: poe2-quant sync --hours 36")
        return 1

    spread = rank_spread_pathways(
        bars=bars,
        window_hours=window_hours,
        catalog=catalog,
        base_currency_id=base_id,
        gold_budget=args.gold,
        capital_budget=args.capital,
        spread_capture=args.spread_capture,
        profile=args.profile,
    )
    base_name = catalog.get(base_id).name_sc
    print(f"=== {league} | 本位: {base_name} | 窗口: {len(window_hours)}h | 预算: {args.gold:,}金 / {args.capital:g}{base_name} | 策略: {args.profile} ===")
    print(f"{'#':>2} {'总分':>5} {'P':>1} {'通货':<20} {'挂单(买→卖)':<22} {'净赚':>5} {'耗金':>6} {'风调/万金':>9} {'原始/万金':>9} {'耗时分':>6} {'安全':>4} {'标签'}")
    for x in spread[:args.top]:
        lot = x["lot"]
        p_mark = "*" if x.get("is_pareto") else " "
        name = f"{x['name_sc']}({x['gold_fee']}g)"
        order = f"{lot['base_in']}→{lot['qty_item']}→{lot['base_out']}"
        tags = ",".join(x["tags_pos"] + x["tags_warn"])
        print(
            f"{x['rank']:>2} {x['score_total']:>5.1f} {p_mark} {name:<20} {order:<22} "
            f"{lot['net_profit']:>5} {lot['gold_total']:>6} {x['adj_gold_eff']:>9.2f} {x['raw_gold_eff']:>9.2f} "
            f"{x['est_fill_minutes']:>6.1f} {x['score_safety']:>4.0f} {tags}"
        )

    tri = rank_triangular_pathways(
        bars=bars,
        window_hours=window_hours,
        catalog=catalog,
        base_currency_id=base_id,
        gold_budget=args.gold,
        capital_budget=args.capital,
        profile=args.profile,
        limit=5,
    )
    if tri:
        print("\n--- Top Triangular Cycles (3-leg) ---")
        for x in tri:
            lot = x["lot"]
            print(
                f"  #{x['rank']} [{x['score_total']:.1f}] {base_name} -> {x['x_name_sc']} -> {x['y_name_sc']} -> {base_name} | "
                f"{lot['base_in']}→{lot['qty_x']}→{lot['qty_y']}→{lot['base_out']} "
                f"净赚={lot['net_profit']} 耗金={lot['gold_total']} 风调/万金={x['adj_gold_eff']:.2f} 耗时={x['est_fill_minutes']}m"
            )
    return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    catalog = MetadataCatalog.from_file()
    conn = storage.connect(args.db)
    try:
        leagues = storage.list_leagues(conn)
        league = args.league or (leagues[0]["league"] if leagues else "Conquerors of Wraeclast")
        base_id = catalog.resolve_base_id(args.base)
        hours = storage.list_league_hours(conn, league)
        bars = storage.load_league_bars(conn, league, hours[0], hours[-1]) if hours else []
    finally:
        conn.close()

    res = run_walk_forward_backtest(
        bars=bars,
        hours=hours,
        catalog=catalog,
        base_currency_id=base_id,
        window=args.window,
        gold_budget=args.gold,
        capital_budget=args.capital,
        profile=args.profile,
        top_k=args.top_k,
    )
    if not res.get("ok"):
        print("Backtest skipped:", res.get("error"))
        return 1
    s = res["strategy"]
    n = res["naive_max_return"]
    print(f"=== Walk-Forward Backtest: {league} | {res['base_name_sc']} | eval={res['eval_hours']}h | window={res['window']}h | top_k={res['top_k']} ===")
    print(
        f"  [{args.profile}] orders={s['orders_placed']} both_fill={s['both_legs_fill_rate']*100:.1f}% "
        f"forfeited_gold={s['forfeited_gold_pct']:.1f}% net={s['total_net_profit_base']:.1f} "
        f"realized/10kG={s['realized_per_10k_gold']:.2f} maxDD={s['max_drawdown']:.1f}"
    )
    print(
        f"  [naive_max] orders={n['orders_placed']} both_fill={n['both_legs_fill_rate']*100:.1f}% "
        f"forfeited_gold={n['forfeited_gold_pct']:.1f}% net={n['total_net_profit_base']:.1f} "
        f"realized/10kG={n['realized_per_10k_gold']:.2f} maxDD={n['max_drawdown']:.1f}"
    )
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    server.serve(host=args.host, port=args.port, db_path=args.db)
    return 0


def cmd_export_static(args: argparse.Namespace) -> int:
    res = static_export.export_static_site(
        out_dir=args.out,
        db_path=args.db,
        sync_hours_count=args.hours if args.sync else 0,
        history_hours=args.history_hours,
    )
    print(
        f"Exported static site -> {res['out_dir']} | league={res['league']} hours={res['hours_count']} "
        f"bands={res['bands_count']} dips={res['dips_count']} items={res['items_count']} "
        f"snapshot={res['snapshot_bytes']/1024:.1f}KB history={res['history_bytes']/1024:.1f}KB"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="poe2-quant", description="PoE 2 Gold-to-Currency quantitative workbench")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sync = sub.add_parser("sync", help="Incrementally download hourly Currency Exchange snapshots from PoE2 CDN")
    p_sync.add_argument("--hours", type=int, default=48)
    p_sync.add_argument("--workers", type=int, default=4)
    p_sync.add_argument("--db", type=Path, default=storage.DEFAULT_DB_PATH)
    p_sync.set_defaults(func=cmd_sync)

    p_rank = sub.add_parser("rank", help="Rank best Gold-to-Currency conversion pathways")
    p_rank.add_argument("--league", default="")
    p_rank.add_argument("--base", default="exalted", choices=["exalted", "divine", "chaos"])
    p_rank.add_argument("--gold", type=int, default=50000)
    p_rank.add_argument("--capital", type=float, default=100.0)
    p_rank.add_argument("--window", type=int, default=12)
    p_rank.add_argument("--spread-capture", type=float, default=0.55)
    p_rank.add_argument("--profile", default="balanced", choices=["balanced", "fast", "gold_max", "low_capital"])
    p_rank.add_argument("--top", type=int, default=15)
    p_rank.add_argument("--db", type=Path, default=storage.DEFAULT_DB_PATH)
    p_rank.set_defaults(func=cmd_rank)

    p_bt = sub.add_parser("backtest", help="Run zero-lookahead walk-forward historical backtest")
    p_bt.add_argument("--league", default="")
    p_bt.add_argument("--base", default="exalted", choices=["exalted", "divine", "chaos"])
    p_bt.add_argument("--gold", type=int, default=50000)
    p_bt.add_argument("--capital", type=float, default=100.0)
    p_bt.add_argument("--window", type=int, default=12)
    p_bt.add_argument("--profile", default="balanced", choices=["balanced", "fast", "gold_max", "low_capital"])
    p_bt.add_argument("--top-k", type=int, default=3)
    p_bt.add_argument("--db", type=Path, default=storage.DEFAULT_DB_PATH)
    p_bt.set_defaults(func=cmd_backtest)

    p_serve = sub.add_parser("serve", help="Start local web quantitative workbench")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--db", type=Path, default=storage.DEFAULT_DB_PATH)
    p_serve.set_defaults(func=cmd_serve)

    p_exp = sub.add_parser("export-static", help="Export static GitHub Pages bundle with compact JSON data")
    p_exp.add_argument("--out", type=Path, default=Path("site"))
    p_exp.add_argument("--sync", action="store_true", help="Sync latest CDN hours before exporting")
    p_exp.add_argument("--hours", type=int, default=72, help="Number of CDN hours to sync when --sync is set")
    p_exp.add_argument("--history-hours", type=int, default=72)
    p_exp.add_argument("--db", type=Path, default=storage.DEFAULT_DB_PATH)
    p_exp.set_defaults(func=cmd_export_static)

    args = ap.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
