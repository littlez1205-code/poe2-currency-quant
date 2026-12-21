from __future__ import annotations

import json
import subprocess
from pathlib import Path

from poe2_quant import static_export
from tests.test_advisor_and_rounds import _seed_market


def test_export_static_site_and_browser_engine_lifecycle(tmp_path: Path):
    db_path = tmp_path / "exp.sqlite3"
    _seed_market(db_path, n_hours=14)
    out_dir = tmp_path / "site"

    res = static_export.export_static_site(out_dir=out_dir, db_path=db_path, sync_hours_count=0, history_hours=72)
    assert res["league"] == "TestLeague"
    assert res["bands_count"] >= 1
    assert (out_dir / "index.html").is_file()
    assert (out_dir / "styles.css").is_file()
    assert (out_dir / "engine.js").is_file()
    assert (out_dir / "app.js").is_file()
    assert (out_dir / ".nojekyll").is_file()

    snap_path = out_dir / "data" / "market_snapshot.json"
    hist_path = out_dir / "data" / "pair_history.json"
    assert snap_path.is_file() and hist_path.is_file()

    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    hist = json.loads(hist_path.read_text(encoding="utf-8"))
    assert json.loads((out_dir / "data/version.json").read_text()) == snap["generated_at"]
    assert snap["schema"] == 1
    assert snap["league"] == "TestLeague"
    assert len(hist) >= 1

    # Verify browser engine.js full lifecycle via Node with in-memory localStorage mock.
    repo_root = Path(__file__).resolve().parents[1]
    engine_js = repo_root / "src" / "poe2_quant" / "static" / "engine.js"
    node_script = f"""
const fs = require('fs');
const assert = require('assert');
const engine = require({json.dumps(str(engine_js))});
const snap = JSON.parse(fs.readFileSync({json.dumps(str(snap_path))}, 'utf8'));
const mem = new Map();
const store = engine.createStore({{
  getItem: (k) => mem.has(k) ? mem.get(k) : null,
  setItem: (k, v) => mem.set(k, String(v)),
}});
const t0 = 1797800000;
let st = store.startRound(snap, {{ d: 0, c: 0, e: 300 }}, t0);
assert.strictEqual(st.active_round.avail_e, 300);
assert.strictEqual(st.mode, 'static');
assert.strictEqual(st.recommendations.length, 0, 'small gains must be excluded');
for (const band of Object.values(snap.bands_12)) {{
  band.sell_lo *= 3;
  band.sell_hi *= 3;
}}
st = store.getCurrentPayload(snap, t0);
const recs = st.recommendations;
assert.ok(recs.length >= 1, 'expected at least 1 recommendation');
const rec = recs[0];
assert.ok(rec.est_profit_e_min >= 100);
st = store.placeOrder(snap, rec, t0 + 10);
assert.strictEqual(st.active_orders.length, 1);
const l1 = st.active_orders[0];
st = store.actOrder(snap, {{ order_id: l1.id, action: 'fill' }}, t0 + 60);
assert.strictEqual(st.active_orders.length, 1);
const l2 = st.active_orders[0];
assert.strictEqual(l2.leg, 2);
assert.strictEqual(l2.status, 'holding');
const availBefore = st.active_round.avail_e;
st = store.actOrder(snap, {{ order_id: l2.id, action: 'place_sell' }}, t0 + 100);
assert.strictEqual(st.active_orders[0].status, 'placed');
st = store.actOrder(snap, {{ order_id: l2.id, action: 'cancel' }}, t0 + 120);
assert.strictEqual(st.active_orders[0].status, 'holding');
assert.strictEqual(st.active_round.avail_e, availBefore);
st = store.actOrder(snap, {{ order_id: l2.id, action: 'fill' }}, t0 + 180);
assert.strictEqual(st.active_orders.length, 0);
st = store.endRound(snap, {{ actual_d: 0, actual_c: 0, actual_e: 320 }}, t0 + 240);
assert.strictEqual(st.active_round, null);
assert.strictEqual(st.past_rounds.length, 1);
st = store.clearPastRounds(snap, t0 + 300);
assert.strictEqual(st.cleared_rounds, 1);
assert.strictEqual(st.past_rounds.length, 0);
console.log('ENGINE_LIFECYCLE_OK');
"""
    proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=True)
    assert "ENGINE_LIFECYCLE_OK" in proc.stdout


def test_currency_catalog_matches_game_names_and_core_icons(tmp_path: Path):
    db_path = tmp_path / "catalog.sqlite3"
    _seed_market(db_path, n_hours=14)
    site = tmp_path / "site"
    static_export.export_static_site(out_dir=site, db_path=db_path, sync_hours_count=0)
    html = (site / "index.html").read_text(encoding="utf-8")
    assert html.index("./currencies.js") < html.index("./app.js")
    js = (site / "currencies.js").read_text(encoding="utf-8")
    catalog = json.loads(js.split("window.POE2Currencies = ", 1)[1].strip().removesuffix(";"))
    source = Path(__file__).resolve().parents[1] / "data/currency_metadata.json"
    metadata = json.loads(source.read_text(encoding="utf-8"))
    for key, item in metadata["items"].items():
        entry = catalog["items"][key]
        assert entry.get("icon", "").startswith("/gen/image/") or (
            entry["art"].startswith("Art/2DItems/") and entry["art"].endswith(".webp")
        )
        assert (entry["tc"], entry["en"]) == (item["name_tc"], item["name_en"])
    for name, key in metadata["base_currencies"].items():
        assert catalog["core"][name[0].upper()] == key
        assert catalog["items"][key]["icon"].startswith("/gen/image/")
