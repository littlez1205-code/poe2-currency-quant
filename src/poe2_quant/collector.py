"""Incremental collector for GGG's public PoE 2 Currency Exchange CDN digests."""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests

from . import storage

CDN_BASE = "https://web.poecdn.com/api/currency-exchange/poe2"
USER_AGENT = "poe2-currency-quant/0.1 (local-workbench)"
PUBLICATION_BUFFER_SECONDS = 300


def latest_closed_hour(now_ts: float | None = None) -> int:
    ts = int(now_ts if now_ts is not None else time.time())
    return ((ts - PUBLICATION_BUFFER_SECONDS) // 3600) * 3600


def fetch_hour_digest(hour_ts: int, timeout: float = 20.0, max_retries: int = 3) -> dict[str, Any]:
    url = f"{CDN_BASE}/{int(hour_ts)}"
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 404:
                return {"next_change_id": int(hour_ts), "markets": []}
            if resp.status_code in (429, 500, 502, 503, 504):
                last_exc = RuntimeError(f"HTTP {resp.status_code} for {url}")
                if attempt < max_retries:
                    time.sleep(1.5 * attempt)
                continue
            raise RuntimeError(f"HTTP {resp.status_code} for {url}")
        except (requests.RequestException, ValueError) as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(1.5 * attempt)
    raise RuntimeError(f"Failed fetching {url}: {last_exc}")


def sync_hours(
    hours: int = 48,
    db_path: Path | None = None,
    max_workers: int = 4,
    now_ts: float | None = None,
    progress_cb=None,
) -> dict[str, Any]:
    hours = max(1, int(hours))
    end_ts = latest_closed_hour(now_ts)
    targets = [end_ts - (hours - 1 - i) * 3600 for i in range(hours)]

    conn = storage.connect(db_path)
    try:
        already = storage.get_synced_hours(conn)
        missing = [ts for ts in targets if ts not in already]
        fetched = 0
        skipped_unsealed = 0
        errors: list[str] = []
        markets_saved = 0

        if missing:
            with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(missing)))) as pool:
                future_map = {pool.submit(fetch_hour_digest, ts): ts for ts in missing}
                for fut in as_completed(future_map):
                    ts = future_map[fut]
                    try:
                        payload = fut.result()
                        next_id = int(payload.get("next_change_id") or ts)
                        if next_id == ts:
                            skipped_unsealed += 1
                            if progress_cb:
                                progress_cb(ts, "unsealed", 0)
                            continue
                        count = storage.save_snapshot(
                            conn,
                            hour_ts=ts,
                            next_change_id=next_id,
                            markets=payload.get("markets") or [],
                        )
                        fetched += 1
                        markets_saved += count
                        if progress_cb:
                            progress_cb(ts, "ok", count)
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"{ts}: {exc}")
                        if progress_cb:
                            progress_cb(ts, "error", 0)

        return {
            "target_hours": hours,
            "already_synced": len(targets) - len(missing),
            "fetched": fetched,
            "skipped_unsealed": skipped_unsealed,
            "markets_saved": markets_saved,
            "errors": errors,
            "latest_closed_hour": end_ts,
            "range": storage.synced_hours_range(conn),
        }
    finally:
        conn.close()


class BackgroundSyncWorker:
    """Daemon worker that keeps local SQLite snapshots up to date continuously."""

    def __init__(
        self,
        db_path: Path | None = None,
        initial_hours: int = 48,
        poll_interval_seconds: int = 300,
        on_synced=None,
    ) -> None:
        self.db_path = Path(db_path or storage.DEFAULT_DB_PATH)
        self.initial_hours = max(1, int(initial_hours))
        self.poll_interval_seconds = max(30, int(poll_interval_seconds))
        self._on_synced = on_synced
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._running = False
        self._is_syncing = False
        self._last_sync_at: int | None = None
        self._last_fetched_count = 0
        self._last_error = ""

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(
                target=self._run_loop,
                name="poe2-bg-sync",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        with self._lock:
            self._running = False
            t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)

    def _run_once(self, hours: int) -> None:
        with self._lock:
            self._is_syncing = True
        try:
            res = sync_hours(hours=hours, db_path=self.db_path, max_workers=3)
            with self._lock:
                self._last_sync_at = int(time.time())
                self._last_fetched_count = int(res.get("fetched") or 0)
                errs = res.get("errors") or []
                self._last_error = "; ".join(errs[:2]) if errs else ""
            if self._on_synced is not None:
                try:
                    self._on_synced()
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._last_sync_at = int(time.time())
                self._last_error = str(exc)
        finally:
            with self._lock:
                self._is_syncing = False

    def _run_loop(self) -> None:
        self._run_once(hours=self.initial_hours)
        while not self._stop_event.wait(self.poll_interval_seconds):
            need_sync = False
            try:
                target_hr = latest_closed_hour()
                conn = storage.connect(self.db_path)
                try:
                    synced = storage.get_synced_hours(conn)
                finally:
                    conn.close()
                if target_hr not in synced:
                    need_sync = True
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._last_error = str(exc)
                need_sync = True
            if need_sync:
                self._run_once(hours=6)

    def trigger_now(self, hours: int = 24) -> None:
        """Record a manual sync result timestamp without colliding with the loop."""
        self._run_once(hours=hours)

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "is_syncing": self._is_syncing,
                "last_sync_at": self._last_sync_at,
                "last_fetched_count": self._last_fetched_count,
                "last_error": self._last_error,
                "poll_interval_seconds": self.poll_interval_seconds,
            }
