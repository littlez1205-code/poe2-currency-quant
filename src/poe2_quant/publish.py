"""GitHub Pages freshness gate, retries and deployment provenance."""
import json
import math
import os
import sys
import time
from pathlib import Path
from urllib.request import urlopen


def target_hour(now):
    return (int(now) // 3600 - 1) * 3600


def due(status, now):
    hour = status.get("hour") if isinstance(status, dict) else None
    return type(hour) is not int or hour != target_hour(now)


def check():
    owner, repo = os.environ["GITHUB_REPOSITORY"].split("/")
    url = f"https://{owner}.github.io/{repo}/data/status.json?v={int(time.time())}"
    try:
        with urlopen(url, timeout=15) as response:
            status = json.load(response)
    except (ValueError, OSError) as exc:
        print(f"Could not verify deployment, requesting refresh: {exc}")
        status = None
    now = time.time()
    refresh = due(status, now)
    print(f"Published: {status}, target: {target_hour(now)}, due: {refresh}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print(f"due={str(refresh).lower()}", file=out)


def validate(snapshot, now):
    hour = snapshot["range"]["max_hour_ts"]
    if type(hour) is not int or hour != target_hour(now) or snapshot["latest_hour_ts"] != hour:
        raise ValueError(f"Wrong market hour {hour}, expected {target_hour(now)}")
    if not snapshot["league"] or not snapshot["bands_12"]:
        raise ValueError("No active league or trading pairs")
    for key in ("divine", "chaos"):
        rate = snapshot["rates_e"][key]
        if type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0:
            raise ValueError(f"Invalid {key} rate")
    return hour


def publication_source(event):
    if event == "workflow_dispatch":
        if os.getenv("MARKET_BACKUP") == "true" or os.getenv("GITHUB_ACTOR") == "github-actions[bot]":
            return "backup"
        return "manual"
    return event


def publish(export, out_dir=Path("site"), clock=time.time, sleep=time.sleep):
    data = out_dir / "data"
    for attempt in range(1, 4):
        try:
            export(out_dir=out_dir, sync_hours_count=72, history_hours=72)
            snapshot = json.loads((data / "market_snapshot.json").read_text(encoding="utf-8"))
            now = clock()
            hour = validate(snapshot, now)
            if json.loads((data / "version.json").read_text()) != snapshot["generated_at"]:
                raise ValueError("Snapshot version mismatch")
            event = os.getenv("GITHUB_EVENT_NAME", "local")
            status = dict(hour=hour, generated_at=snapshot["generated_at"],
                          trigger=event, source=publication_source(event),
                          run_id=os.getenv("GITHUB_RUN_ID"), attempt=attempt)
            snapshot["publication"] = status
            (data / "market_snapshot.json").write_text(
                json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
            (data / "status.json").write_text(json.dumps(status), encoding="utf-8")
            print(status, flush=True)
            return status
        except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
            print(f"Export attempt {attempt} failed: {exc}", flush=True)
            if attempt == 3:
                raise
            sleep(60)


if __name__ == "__main__":
    if "--check" in sys.argv:
        check()
    else:
        from poe2_quant.static_export import export_static_site
        publish(export_static_site)
