"""JLCPCB parts cart: read it, and add lines to it (never checkout).

Endpoints were found by watching the website (see docs/jlcpcb-internal-api.md, section 4):
adding is ``addSmtComponentGoods`` and reading is ``querySmtCartGoods``. The add call
needs the part's internal ``componentId`` and its supply channel (``presaleType``), both
available from a catalogue lookup, so every line is resolved through the catalogue first.
"""

from __future__ import annotations

from typing import Any, Callable, Protocol

from . import bom
from .client import CART_ADD_PATH, CART_PAGE_PATH, PROJECT_BOM_PATH, SAVED_LIST_ITEMS_PATH, SAVED_LISTS_PATH, JlcApiError

# ``goodsType`` 5 is what the "add to cart" button of the parts search page sends.
GOODS_TYPE_PARTS_CART = 5
# One request per chunk keeps a failure local and the body small; a BOM has dozens of lines.
CHUNK = 20


class _Cart(Protocol):
    def get(self, path: str, query: dict[str, Any] | None = None) -> Any: ...
    def post(self, path: str, body: dict[str, Any]) -> Any: ...
    def write(self, path: str, body: dict[str, Any]) -> Any: ...


def _line(g: dict[str, Any]) -> dict[str, Any]:
    """Compact one cart line from the site's ``goodsResultVOList`` entry."""
    return {"code": g["componentCode"], "model": g.get("componentModelEn"), "package": g.get("componentSpecificationEn"),
            "quantity": g["presaleNumber"], "unit_price_usd": g.get("goodsPrice"), "line_usd": g.get("goodsMoney"),
            "stock": g.get("stockCount"), "library": "basic" if g.get("componentLibraryType") == "base" else "extended",
            "channel": g.get("presaleType")}


def view_cart(client: _Cart, max_pages: int = 50) -> dict[str, Any]:
    """Whole cart, read page by page (20 groups per page, the way the website does).

    Returns ``{total_usd, line_count, lines}``. The site groups lines in "cart entries"
    (one part each so far); they are flattened here. ``total_usd`` is the sum of the
    lines read, which includes lines the site has unticked for checkout, so it can
    differ from the website's subtotal.
    """
    lines: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        data = client.post(CART_PAGE_PATH, {"cartType": "", "pageSize": 20, "currentPage": page, "pageNum": page,
                                            "keywords": "", "keyword": ""})
        lines += [_line(g) for entry in data.get("list") or [] for g in entry.get("goodsResultVOList") or []]
        if page >= (data.get("pages") or 0):
            break
    return {"total_usd": round(sum(l["line_usd"] or 0 for l in lines), 2), "line_count": len(lines), "lines": lines}


def saved_lists(client: _Cart) -> list[dict[str, Any]]:
    """Names and ids of "My Saved Lists" (the lists of the Parts Cart > My Saved Lists tab)."""
    return [{"name": d["listName"], "id": d["collectedKeyId"]} for d in client.get(SAVED_LISTS_PATH) or []]


def saved_list_items(client: _Cart, list_name: str | None = None) -> dict[str, Any]:
    """Raw items of one saved list (or of all when ``list_name`` is ``None``), all pages.

    The rows are returned as the site sends them: every list available while this was
    written was empty (the website never filled them for the author), so their exact
    fields could not be observed and are deliberately not remapped.
    """
    rows: list[Any] = []
    page = 1
    while True:
        body: dict[str, Any] = {"pageNum": page, "pageSize": 50, "grouped": False, "keyword": ""}
        if list_name:
            body["listNames"] = [list_name]
        data = client.post(SAVED_LIST_ITEMS_PATH, body)
        rows += data.get("list") or []
        if page >= (data.get("pages") or 0):
            return {"list": list_name, "total": data.get("total", len(rows)), "items": rows}
        page += 1


def plan_lines(part_lookup: Callable[[str], dict[str, Any] | None], wanted: dict[str, int]) -> dict[str, Any]:
    """Resolve ``{code: quantity}`` into cart lines. Unknown / out-of-stock codes go to ``skipped`` with a reason.

    The quantity is raised to the part's MOQ (the site refuses less). Stock is not
    silently truncated: a line above the catalogue stock is skipped so the user decides.
    """
    lines, skipped = [], []
    for code, qty in wanted.items():
        part = part_lookup(code)
        if part is None or not part.get("component_id"):
            skipped.append({"code": code, "reason": "not found in the catalogue"})
            continue
        if part.get("not_buyable"):
            # Never replaced here: another part is a change of the design.
            skipped.append({"code": code, "reason": f"JLCPCB does not sell it any more: {part['not_buyable']}",
                            "alternative": part.get("alternative")})
            continue
        qty = max(qty, part.get("moq") or 1)
        if part["stock"] < qty:
            skipped.append({"code": code, "reason": f"stock {part['stock']} < wanted {qty}"})
            continue
        lines.append({"code": code, "model": part["model"], "quantity": qty, "component_id": part["component_id"],
                      "channel": part["channel"], "unit_price_usd": _unit(part, qty)})
        lines[-1]["line_usd"] = float(bom.billed(qty, lines[-1]["unit_price_usd"])) if lines[-1]["unit_price_usd"] else None
    # Sum of the lines as billed: each one is rounded up to the cent, which matters with dozens of cheap parts.
    total = round(sum(line["line_usd"] or 0 for line in lines), 2)
    return {"lines": lines, "skipped": skipped, "estimated_total_usd": total}


def _unit(part: dict[str, Any], qty: int) -> float | None:
    from . import catalog  # local import: avoids a cycle at module load
    return catalog.price_at(part["prices"], qty)


def add_lines(client: _Cart, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Send the planned ``lines`` to the cart in chunks. Returns one status per request (never raises midway).

    JLCPCB refuses a whole chunk for a single bad part (for example "no longer manufactured", although the catalogue
    shows stock) and then adds none of it. The lines of a refused chunk are therefore sent again one by one, so that only the
    bad part is left out, with its reason. A chunk whose answer was LOST is not sent again: it may have been added.
    """
    results: list[dict[str, Any]] = []
    waiting = [lines[i:i + CHUNK] for i in range(0, len(lines), CHUNK)]
    while waiting:
        chunk = waiting.pop(0)
        body = {"goodsType": GOODS_TYPE_PARTS_CART, "turnBuy": False,
                "smtComponentAddCartGoodsVOS": [{"componentCode": l["code"], "lcscComponentId": l["component_id"],
                                                 "presaleNumber": l["quantity"], "presaleType": l["channel"]}
                                                for l in chunk]}
        try:
            client.write(CART_ADD_PATH, body)
            results.append({"codes": [l["code"] for l in chunk], "status": "added"})
        except JlcApiError as exc:
            # ``code`` is empty when the server refused the address itself (403): no line would do better.
            if len(chunk) > 1 and exc.code is not None:
                waiting = [[line] for line in chunk] + waiting
            else:
                results.append({"codes": [l["code"] for l in chunk], "status": "failed", "error": str(exc)})
        except Exception as exc:  # report and continue: the other chunks are independent
            results.append({"codes": [l["code"] for l in chunk], "status": "failed", "error": str(exc)})
    return results


def bom_wanted(bom_csv: str, boards: int, owned: dict[str, int], only_missing: bool, spares: bool,
               part_lookup: Callable[[str], dict[str, Any] | None]) -> dict[str, int]:
    """Quantities to put in the cart for a BOM.

    ``only_missing`` subtracts what you already own. ``spares`` applies the free-spares rule of
    ``bom.fill_minimum_line`` (JLCPCB bills whole cents, so the end of a cent is free).
    """
    wanted: dict[str, int] = {}
    for code, per_board in bom.parse_bom_csv(bom_csv).items():
        need = per_board * boards - (owned.get(code, 0) if only_missing else 0)
        if need <= 0:
            continue
        part = part_lookup(code)
        if part and spares:
            need, _ = bom.fill_minimum_line(part["prices"], max(need, part.get("moq") or 1), part["stock"])
        wanted[code] = need
    return wanted


def project_need(client: _Cart, gerber_file_id: str, boards: int) -> dict[str, Any]:
    """Parts that JLCPCB needs to assemble ``boards`` boards, read in the BOM attached to a Gerber file.

    ``need`` maps a code to ``{"placed", "required"}``. ``required`` is JLCPCB's own number: it includes the parts lost by
    its machines (for example 110 for 95 placed), without which it asks to complete the stock before the assembly.
    ``unmatched`` lists the BOM lines without a selected part, for instance those bought elsewhere.
    """
    data = client.get(PROJECT_BOM_PATH, {"projectFileBizKey": gerber_file_id, "patchNum": boards})
    need: dict[str, dict[str, int]] = {}
    unmatched = []
    for row in data.get("componentInfoList") or []:
        references = [r for side in ("topDesignators", "bottomDesignators") for r in (row.get(side) or "").split(",") if r.strip()]
        placed, required = len(references) * boards, row.get("totalNum") or 0
        # 1 = ticked on the website. An unticked line is not assembled, so its part must not be bought.
        if not row.get("componentCode") or row.get("selectStatus") != 1:
            unmatched.append({"references": ",".join(references), "name": row.get("name"), "code": row.get("componentCode")})
            continue
        entry = need.setdefault(row["componentCode"], {"placed": 0, "required": 0})
        entry["placed"] += placed
        entry["required"] += max(required, placed)
    return {"need": need, "unmatched": unmatched}


def plan_project(need: dict[str, dict[str, int]], owned: dict[str, int], in_cart: dict[str, int],
                 part_lookup: Callable[[str], dict[str, Any] | None]) -> dict[str, Any]:
    """Cart lines for what is missing: need, minus the stock, minus what already waits in the cart.

    The cart is subtracted because adding is cumulative: without it, a second run would buy everything twice. Each line
    is then filled to the end of the cent billed. ``covered`` lists the codes for which nothing is bought.
    """
    wanted, covered, detail = {}, [], {}
    # Asked once per code: the plan below needs the same answers, and each one is a request to JLCPCB.
    parts: dict[str, dict[str, Any] | None] = {}
    for code, quantity in need.items():
        have = {"owned": owned.get(code, 0), "in_cart": in_cart.get(code, 0)}
        missing = quantity["required"] - have["owned"] - have["in_cart"]
        if missing <= 0:
            covered.append({"code": code, **quantity, **have})
            continue
        part = parts[code] = part_lookup(code)
        wanted[code] = missing
        if part:
            wanted[code], _ = bom.fill_minimum_line(part["prices"], max(missing, part.get("moq") or 1), part["stock"])
        detail[code] = {**quantity, **have, "missing": missing}
    plan = plan_lines(parts.get, wanted)
    for line in plan["lines"]:
        line.update(detail[line["code"]], spare=line["quantity"] - detail[line["code"]]["missing"])
    for line in plan["skipped"]:
        line.update(detail[line["code"]])
    return {**plan, "covered": covered}
