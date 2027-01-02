# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Cross-check a bill of materials (BOM) with your inventory and the catalogue."""

from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from typing import Any, Callable

from . import catalog

_CODE = re.compile(r"^C\d{3,9}$")


def parse_bom_csv(text: str) -> dict[str, int]:
    """Parse a BOM CSV (KiCad/JLCPCB style) into ``{lcsc_code: quantity}``.

    The LCSC column is found by header name (``LCSC``, ``LCSC Part #``,
    ``JLCPCB Part #``, ``Supplier Part``). Quantity comes from a ``Qty`` /
    ``Quantity`` column; if absent it is the number of designators on the line.
    Lines without a valid ``Cxxxxxx`` code are ignored.
    """
    # The csv.Sniffer guesses wrongly on short or heavily quoted files (it returned a
    # nonsense delimiter on a 3-column BOM), so count the candidates on the header line instead.
    header_line = text.lstrip("\ufeff").splitlines()[0] if text.strip() else ""
    delimiter = max(",;\t", key=lambda d: (header_line.count(d), d == ","))
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter=delimiter)
    headers = reader.fieldnames or []
    code_col = next((h for h in headers if re.search(r"lcsc|jlc.*part|supplier part", h, re.I)), None)
    qty_col = next((h for h in headers if re.fullmatch(r"\s*(qty|quantity)\s*", h, re.I)), None)
    ref_col = next((h for h in headers if re.search(r"designator|reference", h, re.I)), None)
    if code_col is None:
        raise ValueError(f"No LCSC part-number column found in headers: {headers}")
    need: dict[str, int] = defaultdict(int)
    for row in reader:
        code = (row.get(code_col) or "").strip()
        if not _CODE.match(code):
            continue
        if qty_col and (row.get(qty_col) or "").strip().isdigit():
            need[code] += int(row[qty_col])
        elif ref_col:
            need[code] += len([r for r in re.split(r"[,\s]+", row.get(ref_col) or "") if r])
        else:
            need[code] += 1
    return dict(need)


# JLCPCB bills at least 0.01 USD per order line (observed on the checkout page).
# A line cheaper than that costs the same as 0.01 USD worth of parts, so the
# spare parts are free: we buy as many as 0.01 USD pays for and keep them in stock.
MIN_LINE_USD = 0.01
# Upper bound of the top-up search, so a 0.0001 USD part does not yield 100 000 spares.
MAX_TOPUP_QTY = 1000


def fill_minimum_line(prices: list[dict[str, Any]], needed: int, stock: int) -> tuple[int, float | None]:
    """Return ``(qty, billed_cost_usd)`` for one order line, using the 0.01 USD minimum.

    ``needed`` is the quantity required after applying the MOQ. If ``needed`` parts
    cost less than ``MIN_LINE_USD`` the quantity is raised to the largest one that still
    costs at most ``MIN_LINE_USD`` (price tiers are honoured, so the unit price may drop
    while the quantity grows). The quantity is capped by the catalogue ``stock`` and by
    ``MAX_TOPUP_QTY``; ``needed`` itself is never reduced. Returns ``(needed, None)`` when
    the part has no price.
    """
    unit = catalog.price_at(prices, needed)
    if unit is None:
        return needed, None
    qty = needed
    if needed * unit < MIN_LINE_USD:
        # Linear scan: tiers make the cost non-monotonic, so a closed form would be fragile.
        for q in range(needed + 1, min(max(stock, needed), MAX_TOPUP_QTY) + 1):
            if q * (catalog.price_at(prices, q) or unit) <= MIN_LINE_USD + 1e-9:
                qty = q
    cost = qty * (catalog.price_at(prices, qty) or unit)
    return qty, round(max(cost, MIN_LINE_USD), 4)


def analyse_bom(client: catalog._Poster, need: dict[str, int], inventory: list[dict[str, Any]],
                boards: int = 1,
                part_lookup: Callable[[str], dict[str, Any] | None] | None = None) -> dict[str, Any]:
    """For each BOM line report what you own, what is missing, and the cost to buy the gap.

    ``boards`` multiplies the per-board quantities. The purchase quantity is
    raised to the catalogue MOQ, then topped up for free to the 0.01 USD minimum
    line price (see ``fill_minimum_line``); ``spare_qty`` is the part of the
    purchase beyond what is missing. Cost uses the price tier of the final quantity.
    ``part_lookup`` replaces the live catalogue query (used to add the cache fallback).
    """
    lookup = part_lookup or (lambda code: catalog.get_part(client, code))
    owned = {i["code"]: i["quantity"] for i in inventory}
    lines, total = [], 0.0
    for code, per_board in sorted(need.items()):
        required = per_board * boards
        missing = max(0, required - owned.get(code, 0))
        part = lookup(code)
        line: dict[str, Any] = {"code": code, "required": required, "owned": owned.get(code, 0), "missing": missing,
                                "model": part and part["model"], "library": part and part["library"],
                                "catalogue_stock": part and part["stock"]}
        if missing and part:
            qty, cost = fill_minimum_line(part["prices"], max(missing, part["moq"] or 1), part["stock"])
            line.update(buy_qty=qty, spare_qty=qty - missing,
                        unit_price_usd=catalog.price_at(part["prices"], qty), buy_cost_usd=cost)
            total += line["buy_cost_usd"] or 0.0
            if part["stock"] < qty:
                line["warning"] = "catalogue stock lower than the quantity to buy"
        elif missing:
            line["warning"] = "not found in the catalogue (withdrawn or Global Sourcing)"
        lines.append(line)
    return {"boards": boards, "total_buy_cost_usd": round(total, 2), "lines": lines}
