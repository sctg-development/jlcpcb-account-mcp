# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Your own JLCPCB parts inventory ("My Inventory") and its valuation."""

from __future__ import annotations

from typing import Any, Callable

from . import catalog
from .client import INVENTORY_PATH

INVENTORY_PAGE_SIZE = 100  # hard cap enforced by the API ("pageSize cannot exceed 100")


def fetch_inventory(client: catalog._Poster, keyword: str = "") -> list[dict[str, Any]]:
    """Read every line of the user's inventory (or only those matching ``keyword``, e.g. one LCSC code).

    ``quantity`` is ``privateStock``: the physical parts you own. ``idle_stock``
    and ``shop_stock`` are other JLCPCB-side buckets kept for completeness.
    """
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        body = {"pageNum": page, "pageSize": INVENTORY_PAGE_SIZE, "keyWord": keyword, "inStock": False,
                "partsTypeList": [], "pcbaTypeList": [], "sortField": "updateTime", "sortOrder": "desc"}
        data = client.post(INVENTORY_PATH, body)
        rows = data.get("list") or []
        items.extend({
            "code": r["componentCode"], "model": r.get("componentModel"), "package": r.get("componentSpecification"),
            "brand": r.get("componentBrand"), "category": r.get("firstTypeNameEn"),
            "library": "basic" if r.get("partsType") == "BASIC" else "extended",
            "quantity": r.get("privateStock") or 0, "idle_stock": r.get("idleStock") or 0,
            "shop_stock": r.get("overseasShopStock") or 0, "warn_quantity": r.get("warnQuantity"),
        } for r in rows)
        if not rows or len(items) >= data.get("total", 0):
            return items
        page += 1


def value_inventory(client: catalog._Poster, items: list[dict[str, Any]],
                    part_lookup: Callable[[str], dict[str, Any] | None] | None = None) -> dict[str, Any]:
    """Estimate replacement cost: quantity x catalogue price of the tier containing that quantity.

    This is *not* what you paid. Parts missing from the catalogue (withdrawn,
    Global Sourcing) are listed in ``unpriced`` and excluded from the total.
    ``part_lookup`` replaces the live catalogue query (used to add the cache fallback).
    """
    lookup = part_lookup or (lambda code: catalog.get_part(client, code))
    lines, unpriced, total = [], [], 0.0
    for item in items:
        if item["quantity"] <= 0:
            continue
        part = lookup(item["code"])
        unit = catalog.price_at(part["prices"], item["quantity"]) if part else None
        if unit is None:
            unpriced.append(item["code"])
            continue
        value = round(item["quantity"] * unit, 4)
        total += value
        lines.append({"code": item["code"], "model": item["model"], "quantity": item["quantity"],
                      "unit_price_usd": unit, "value_usd": value})
    return {"total_usd": round(total, 2), "lines": lines, "unpriced": unpriced}
