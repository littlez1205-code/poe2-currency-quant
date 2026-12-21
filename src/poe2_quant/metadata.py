"""Metadata catalog backed by exported PoE 2 client CurrencyExchange tables."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_METADATA_PATH = Path(__file__).resolve().parents[2] / "data" / "currency_metadata.json"

BASE_CURRENCIES: dict[str, str] = {
    "exalted": "Metadata/Items/Currency/CurrencyAddModToRare",
    "divine": "Metadata/Items/Currency/CurrencyModValues",
    "chaos": "Metadata/Items/Currency/CurrencyRerollRare",
}


@dataclass(frozen=True)
class ItemMeta:
    item_id: str
    name_sc: str
    name_tc: str
    name_en: str
    category_id: str
    category_sc: str
    category_en: str
    gold_fee: int
    fee_known: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "name_sc": self.name_sc,
            "name_tc": self.name_tc,
            "name_en": self.name_en,
            "category_id": self.category_id,
            "category_sc": self.category_sc,
            "category_en": self.category_en,
            "gold_fee": self.gold_fee,
            "fee_known": self.fee_known,
        }


class MetadataCatalog:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.patch: str = str(payload.get("patch") or "")
        self.exported_at: str = str(payload.get("exported_at") or "")
        self.base_currencies: dict[str, str] = dict(payload.get("base_currencies") or BASE_CURRENCIES)
        self.categories: dict[str, dict[str, Any]] = dict(payload.get("categories") or {})
        self._items: dict[str, ItemMeta] = {}
        for item_id, raw in (payload.get("items") or {}).items():
            self._items[item_id] = self._build_meta(item_id, raw)
        self._fallbacks: dict[str, ItemMeta] = {}
        for item_id, raw in (payload.get("base_item_fallbacks") or {}).items():
            self._fallbacks[item_id] = self._build_meta(item_id, raw)

    def _build_meta(self, item_id: str, raw: dict[str, Any]) -> ItemMeta:
        cat_id = str(raw.get("category_id") or "")
        cat = self.categories.get(cat_id) or {}
        fee = int(raw.get("gold_fee") or 0)
        fee_known = bool(raw.get("fee_known", fee > 0)) and fee > 0
        return ItemMeta(
            item_id=item_id,
            name_sc=str(raw.get("name_sc") or raw.get("name_tc") or raw.get("name_en") or item_id),
            name_tc=str(raw.get("name_tc") or raw.get("name_en") or item_id),
            name_en=str(raw.get("name_en") or item_id),
            category_id=cat_id,
            category_sc=str(cat.get("name_sc") or cat.get("name_tc") or cat.get("name_en") or "其他"),
            category_en=str(cat.get("name_en") or "Other"),
            gold_fee=fee,
            fee_known=fee_known,
        )

    @classmethod
    def from_file(cls, path: Path | None = None) -> "MetadataCatalog":
        target = path or DEFAULT_METADATA_PATH
        return cls(json.loads(target.read_text(encoding="utf-8")))

    def get(self, item_id: str) -> ItemMeta:
        if item_id in self._items:
            return self._items[item_id]
        if item_id in self._fallbacks:
            return self._fallbacks[item_id]
        short = item_id.rsplit("/", 1)[-1]
        return ItemMeta(
            item_id=item_id,
            name_sc=short,
            name_tc=short,
            name_en=short,
            category_id="",
            category_sc="未知",
            category_en="Unknown",
            gold_fee=0,
            fee_known=False,
        )

    def resolve_base_id(self, base_key: str) -> str:
        key = (base_key or "exalted").strip()
        if key in self.base_currencies:
            return self.base_currencies[key]
        if key.lower() in self.base_currencies:
            return self.base_currencies[key.lower()]
        return key

    def base_key_for(self, item_id: str) -> str:
        for k, v in self.base_currencies.items():
            if v == item_id:
                return k
        return item_id

    def base_currency_list(self) -> list[dict[str, Any]]:
        out = []
        for key, item_id in self.base_currencies.items():
            m = self.get(item_id)
            out.append({"key": key, **m.to_dict()})
        return out

    def exchange_items(self) -> list[ItemMeta]:
        return list(self._items.values())

    def category_list(self) -> list[dict[str, Any]]:
        used = {m.category_id for m in self._items.values() if m.category_id}
        out = [
            {
                "id": cid,
                "name_sc": c.get("name_sc") or c.get("name_en") or cid,
                "name_en": c.get("name_en") or cid,
            }
            for cid, c in sorted(self.categories.items(), key=lambda kv: kv[1].get("index", 999))
            if cid in used
        ]
        return out
