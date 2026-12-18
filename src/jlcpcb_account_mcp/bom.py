"""Cross-check a bill of materials (BOM) with your inventory and the catalogue."""

from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from typing import Any

from . import catalog

_CODE = re.compile(r"^C\d{3,9}$")


def parse_bom_csv(text: str) -> dict[str, int]:
    """Parse a BOM CSV (KiCad/JLCPCB style) into ``{lcsc_code: quantity}``.

    The LCSC column is found by header name (``LCSC``, ``LCSC Part #``,
    ``JLCPCB Part #``, ``Supplier Part``). Quantity comes from a ``Qty`` /
    ``Quantity`` column; if absent it is the number of designators on the line.
    Lines without a valid ``Cxxxxxx`` code are ignored.
    """
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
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


def analyse_bom(client: catalog._Poster, need: dict[str, int], inventory: list[dict[str, Any]],
                boards: int = 1) -> dict[str, Any]:
    """For each BOM line report what you own, what is missing, and the cost to buy the gap.

    ``boards`` multiplies the per-board quantities. The purchase quantity is
    raised to the catalogue MOQ; cost uses the price tier of that quantity.
    """
    owned = {i["code"]: i["quantity"] for i in inventory}
    lines, total = [], 0.0
    for code, per_board in sorted(need.items()):
        required = per_board * boards
        missing = max(0, required - owned.get(code, 0))
        part = catalog.get_part(client, code)
        line: dict[str, Any] = {"code": code, "required": required, "owned": owned.get(code, 0), "missing": missing,
                                "model": part and part["model"], "library": part and part["library"],
                                "catalogue_stock": part and part["stock"]}
        if missing and part:
            qty = max(missing, part["moq"] or 1)
            unit = catalog.price_at(part["prices"], qty)
            line.update(buy_qty=qty, unit_price_usd=unit, buy_cost_usd=round(qty * unit, 4) if unit else None)
            total += line["buy_cost_usd"] or 0.0
            if part["stock"] < qty:
                line["warning"] = "catalogue stock lower than the quantity to buy"
        elif missing:
            line["warning"] = "not found in the catalogue (withdrawn or Global Sourcing)"
        lines.append(line)
    return {"boards": boards, "total_buy_cost_usd": round(total, 2), "lines": lines}
