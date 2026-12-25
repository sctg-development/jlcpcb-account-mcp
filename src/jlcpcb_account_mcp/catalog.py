"""Catalogue search and part lookup on top of ``selectSmtComponentList/v2``.

Quirks of that endpoint (all verified against the live site, see
docs/jlcpcb-internal-api.md) that shape this module:

* ``paramList`` is ignored and ``componentAttributeList`` makes the server fail,
  so parametric filtering (power, resistance, ...) is applied client-side on the
  ``attributes`` array of every returned row.
* Non-ASCII keywords such as ``"1k\u03a9"`` return nothing; use ``"1k"``.
* Results are paged (max 100 rows per call).
"""

from __future__ import annotations

from typing import Any, Protocol

from . import units
from .client import CATALOG_PATH

PAGE_SIZE = 100
# presaleType values: "stock" = JLCPCB immediate stock; "buy"/"post" = other supply channels.
STOCK_CHANNELS = ("stock", "buy", "post")


class _Poster(Protocol):
    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]: ...


def normalize_keyword(keyword: str) -> str:
    """Drop ohm signs, which make the search return zero rows."""
    return keyword.replace("\u03a9", "").replace("\u2126", "").strip()


def _list_body(keyword: str, package: str | None, channel: str, page: int) -> dict[str, Any]:
    return {
        "currentPage": page, "pageSize": PAGE_SIZE, "presaleType": channel, "searchType": 2,
        "keyword": normalize_keyword(keyword), "componentLibraryType": None, "stockFlag": None,
        "stockSort": None, "firstSortName": None, "secondSortName": None, "searchSource": "search",
        "sortASC": "", "sortMode": "", "componentBrandList": [],
        "componentSpecificationList": [package] if package else [],
        "componentAttributeList": [], "paramList": [], "startStockNumber": None,
        "productTypeIdList": [], "componentTypeIdList": [], "firstSortNameList": [],
    }


def to_part(row: dict[str, Any], channel: str = "stock") -> dict[str, Any]:
    """Convert a raw API row into the compact structure exposed to the assistant."""
    return {
        "code": row.get("componentCode"),
        # Internal numeric id (the cart API calls it ``lcscComponentId``).
        "component_id": row.get("componentId"),
        "model": row.get("componentModelEn"),
        "brand": row.get("componentBrandEn"),
        "package": row.get("componentSpecificationEn"),
        "type": row.get("componentTypeEn"),
        "description": row.get("describe"),
        # "base" = Basic part (no extra feeder fee on JLCPCB assembly), "expand" = Extended.
        "library": "basic" if row.get("componentLibraryType") == "base" else "extended",
        "preferred": bool(row.get("preferredComponentFlag")),
        "attributes": {a["attribute_name_en"]: a.get("attribute_value_name")
                       for a in row.get("attributes") or [] if a.get("attribute_name_en")},
        "stock": row.get("stockCount") or 0,
        "orderable_now": row.get("canPresaleNumber"),
        "moq": row.get("minPurchaseNum"),
        "assembly_lot": row.get("leastPatchNumber"),
        "reel_size": row.get("encapsulationNumber"),
        "prices": [{"from": t["startNumber"], "to": None if t["endNumber"] < 0 else t["endNumber"],
                    "unit_price_usd": t["productPrice"]} for t in row.get("componentPrices") or []],
        "channel": channel,
        # A withdrawn part keeps its stock and its prices in the catalogue, but the cart refuses it: only this text says so.
        "not_buyable": row.get("noBuyReason") or None,
        # Code proposed by JLCPCB instead. To be checked by a person: same model does not prove same variant.
        "alternative": row.get("componentAlternativesCode") or None,
        # "file" = signed link on JLCPCB storage (preferred, expires), "lcsc" = public lcsc.com link.
        "datasheet": {"file": row.get("dataManualFileAccessIdUrl"), "lcsc": row.get("dataManualUrl"),
                      "official": row.get("dataManualOfficialLink") or None},
    }


def price_at(prices: list[dict[str, Any]], qty: int) -> float | None:
    """Unit price (USD) of the tier containing ``qty``; ``None`` if there is no tier."""
    for tier in prices:
        if qty >= tier["from"] and (tier["to"] is None or qty <= tier["to"]):
            return tier["unit_price_usd"]
    return prices[0]["unit_price_usd"] if prices else None


def part_matches(part: dict[str, Any], *, type_contains: str | None, attributes: dict[str, str] | None,
                 min_stock: int, basic_only: bool) -> bool:
    """Apply every client-side filter to one part (all must pass)."""
    if part["stock"] < min_stock or (basic_only and part["library"] != "basic"):
        return False
    if type_contains and type_contains.lower() not in (part["type"] or "").lower():
        return False
    return all(units.matches(part["attributes"].get(name), spec) for name, spec in (attributes or {}).items())


def search_parts(client: _Poster, keyword: str, *, package: str | None = None,
                 type_contains: str | None = None, attributes: dict[str, str] | None = None,
                 min_stock: int = 1, basic_only: bool = False, channel: str = "stock",
                 max_pages: int = 10) -> dict[str, Any]:
    """Search the catalogue, filter client-side, and return ``{matches, scanned, api_total}``.

    ``scanned`` can be lower than ``api_total`` if ``max_pages`` was reached; the
    caller should then narrow the keyword. Rows are fetched until the API total is read.
    """
    scanned: list[dict[str, Any]] = []
    total = None
    for page in range(1, max_pages + 1):
        info = client.post(CATALOG_PATH, _list_body(keyword, package, channel, page)).get("componentPageInfo") or {}
        total = info.get("total", 0) if total is None else total
        rows = info.get("list") or []
        scanned.extend(to_part(r, channel) for r in rows)
        if not rows or len(scanned) >= total:
            break
    matches = [p for p in scanned if part_matches(p, type_contains=type_contains, attributes=attributes,
                                                  min_stock=min_stock, basic_only=basic_only)]
    matches.sort(key=lambda p: price_at(p["prices"], 1) or float("inf"))
    return {"api_total": total, "scanned": len(scanned), "truncated": len(scanned) < (total or 0), "matches": matches}


def get_part(client: _Poster, code: str) -> dict[str, Any] | None:
    """Look up one LCSC/JLCPCB part number (``C105637``), trying each supply channel in turn."""
    for channel in STOCK_CHANNELS:
        info = client.post(CATALOG_PATH, _list_body(code, None, channel, 1)).get("componentPageInfo") or {}
        for row in info.get("list") or []:
            if row.get("componentCode") == code:
                return to_part(row, channel)
    return None
