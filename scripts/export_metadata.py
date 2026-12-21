#!/usr/bin/env python3
"""Export PoE 2 CurrencyExchange metadata (names + exact GoldPurchaseFee) from kb-unpack."""
from __future__ import annotations

import argparse
import gzip
import json
import re
from pathlib import Path
from typing import Any


def load_table(root: Path, table: str, lang: str = "English") -> list[dict[str, Any]]:
    path = root / "tables" / lang / f"{table}.json.gz"
    raw = json.loads(gzip.open(path, "rt", encoding="utf-8").read())
    cols = [c["name"] if isinstance(c, dict) else c for c in raw["columns"]]
    return [dict(zip(cols, row)) for row in raw["rows"]]


def load_t2s_map(t2s_js: Path | None) -> dict[str, str]:
    if t2s_js is None or not t2s_js.exists():
        return {}
    text = t2s_js.read_text(encoding="utf-8")
    m = re.search(r'T2S_PAIRS\s*=\s*"([^"]+)"', text)
    if not m:
        return {}
    pairs = m.group(1)
    return {pairs[i]: pairs[i + 1] for i in range(0, len(pairs) - 1, 2)}


def to_sc(text: str, mapping: dict[str, str]) -> str:
    if not text or not mapping:
        return text
    return "".join(mapping.get(ch, ch) for ch in text)


def export_metadata(unpack_root: Path, output_path: Path, t2s_js: Path | None) -> dict[str, Any]:
    manifest = json.loads((unpack_root / "manifest.json").read_text(encoding="utf-8"))
    t2s = load_t2s_map(t2s_js)

    bit_en = load_table(unpack_root, "BaseItemTypes", "English")
    bit_tc = load_table(unpack_root, "BaseItemTypes", "Traditional Chinese")
    ce_rows = load_table(unpack_root, "CurrencyExchange", "English")
    cec_en = load_table(unpack_root, "CurrencyExchangeCategories", "English")
    cec_tc = load_table(unpack_root, "CurrencyExchangeCategories", "Traditional Chinese")

    categories: dict[str, dict[str, Any]] = {}
    for idx, row in enumerate(cec_en):
        cid = str(row.get("Id") or f"cat_{idx}")
        name_en = str(row.get("Name") or cid)
        name_tc = str(cec_tc[idx].get("Name") or name_en)
        categories[cid] = {
            "index": idx,
            "id": cid,
            "name_en": name_en,
            "name_tc": name_tc,
            "name_sc": to_sc(name_tc, t2s),
        }

    items: dict[str, dict[str, Any]] = {}
    zero_fee = 0
    for row in ce_rows:
        bi = row.get("Item")
        if bi is None or not (0 <= bi < len(bit_en)):
            continue
        b_en = bit_en[bi]
        b_tc = bit_tc[bi]
        item_id = str(b_en.get("Id") or "")
        if not item_id:
            continue
        fee = int(row.get("GoldPurchaseFee") or 0)
        if fee <= 0:
            zero_fee += 1
        cat_idx = row.get("Category")
        cat_id = str(cec_en[cat_idx].get("Id") or "") if cat_idx is not None and 0 <= cat_idx < len(cec_en) else ""
        sub_idx = row.get("SubCategory")
        sub_id = str(cec_en[sub_idx].get("Id") or "") if sub_idx is not None and 0 <= sub_idx < len(cec_en) else ""
        name_en = str(b_en.get("Name") or item_id)
        name_tc = str(b_tc.get("Name") or name_en)
        items[item_id] = {
            "item_id": item_id,
            "name_en": name_en,
            "name_tc": name_tc,
            "name_sc": to_sc(name_tc, t2s),
            "category_id": cat_id,
            "sub_category_id": sub_id,
            "gold_fee": fee,
            "fee_known": fee > 0,
            "enabled_challenge": bool(row.get("EnabledInChallengeLeague")),
            "enabled_standard": bool(row.get("EnabledInStandardLeague")),
        }

    # Record fallback names for Currency/Gem/SoulCore/MapFragment items not in CurrencyExchange yet.
    base_item_fallbacks: dict[str, dict[str, Any]] = {}
    prefixes = (
        "Metadata/Items/Currency/",
        "Metadata/Items/SoulCores/",
        "Metadata/Items/Gems/",
        "Metadata/Items/AtlasInvitations/",
        "Metadata/Items/MapFragments/",
    )
    for bi, b_en in enumerate(bit_en):
        item_id = str(b_en.get("Id") or "")
        if not item_id or item_id in items or not item_id.startswith(prefixes):
            continue
        b_tc = bit_tc[bi]
        name_en = str(b_en.get("Name") or item_id)
        name_tc = str(b_tc.get("Name") or name_en)
        base_item_fallbacks[item_id] = {
            "item_id": item_id,
            "name_en": name_en,
            "name_tc": name_tc,
            "name_sc": to_sc(name_tc, t2s),
            "category_id": "",
            "sub_category_id": "",
            "gold_fee": 0,
            "fee_known": False,
        }

    payload = {
        "patch": manifest.get("patch", ""),
        "exported_at": manifest.get("exported_at", ""),
        "base_currencies": {
            "exalted": "Metadata/Items/Currency/CurrencyAddModToRare",
            "divine": "Metadata/Items/Currency/CurrencyModValues",
            "chaos": "Metadata/Items/Currency/CurrencyRerollRare",
        },
        "categories": categories,
        "items": items,
        "base_item_fallbacks": base_item_fallbacks,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"Exported patch={payload['patch']} items={len(items)} "
        f"zero_fee={zero_fee} categories={len(categories)} fallbacks={len(base_item_fallbacks)} -> {output_path}"
    )
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(description="Export PoE 2 CurrencyExchange metadata JSON")
    ap.add_argument("unpack_root", type=Path, help="Path to kb-unpack checkout")
    ap.add_argument("--out", type=Path, default=Path("data/currency_metadata.json"))
    ap.add_argument("--t2s", type=Path, default=None, help="Optional path to t2s.js (T2S_PAIRS)")
    args = ap.parse_args()
    export_metadata(args.unpack_root, args.out, args.t2s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
