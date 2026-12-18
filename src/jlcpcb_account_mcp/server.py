"""MCP server entry point: exposes the read-only tools to an AI assistant."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from . import bom, catalog, inventory
from .client import JlcClient

mcp = FastMCP("jlcpcb-account")
# One shared client: its lock serialises and throttles every call to JLCPCB.
_client = JlcClient(port=int(os.environ.get("JLCPCB_CDP_PORT", "9222")))


@mcp.tool()
async def my_inventory(query: str = "", min_quantity: int = 1) -> list[dict[str, Any]]:
    """List the parts you own in your JLCPCB "My Inventory".

    ``query`` filters (case-insensitive) on code, model, package, brand or category.
    ``quantity`` is your physical stock. Use this BEFORE proposing a purchase.
    """
    items = await asyncio.to_thread(inventory.fetch_inventory, _client)
    q = query.lower()
    return [i for i in items if i["quantity"] >= min_quantity
            and (not q or q in " ".join(str(v) for v in i.values()).lower())]


@mcp.tool()
async def search_catalogue(keyword: str, package: str | None = None, type_contains: str | None = None,
                           attributes: dict[str, str] | None = None, min_stock: int = 1,
                           basic_only: bool = False, channel: str = "stock",
                           mark_owned: bool = True) -> dict[str, Any]:
    """Search the JLCPCB catalogue for purchasable parts (stock, price tiers, MOQ).

    keyword: ASCII text, e.g. "1k 0603" (do not use the ohm sign).
    package: exact package key, e.g. "0603". Note "0603x2" is a resistor ARRAY.
    type_contains: e.g. "Chip Resistor" to drop ferrite beads/thermistors.
    attributes: client-side filters on part attributes, e.g.
      {"Resistance": "1k\u03a9", "Power(Watts)": ">=75mW", "Tolerance": "1%"}.
    channel: "stock" = JLCPCB immediate stock (default); "buy"/"post" = other channels.
    mark_owned: add ``owned_quantity`` from your inventory to each match.
    Results are sorted by unit price at quantity 1. ``truncated`` means the keyword
    was too broad: narrow it.
    """
    result = await asyncio.to_thread(catalog.search_parts, _client, keyword, package=package,
                                     type_contains=type_contains, attributes=attributes,
                                     min_stock=min_stock, basic_only=basic_only, channel=channel)
    if mark_owned:
        owned = {i["code"]: i["quantity"] for i in await asyncio.to_thread(inventory.fetch_inventory, _client)}
        for part in result["matches"]:
            part["owned_quantity"] = owned.get(part["code"], 0)
    return result


@mcp.tool()
async def get_part(code: str) -> dict[str, Any] | None:
    """Full catalogue details (stock, price tiers, MOQ, attributes) for one LCSC code like "C105637"."""
    return await asyncio.to_thread(catalog.get_part, _client, code)


@mcp.tool()
async def inventory_value() -> dict[str, Any]:
    """Estimate the replacement value of your inventory at current catalogue prices (USD)."""
    items = await asyncio.to_thread(inventory.fetch_inventory, _client)
    return await asyncio.to_thread(inventory.value_inventory, _client, items)


@mcp.tool()
async def check_bom(bom_csv: str, boards: int = 1) -> dict[str, Any]:
    """Compare a BOM (CSV text with an LCSC part-number column) with your inventory.

    Returns per line: required, owned, missing, catalogue stock, and the cost to buy the gap.
    JLCPCB bills at least 0.01 USD per line, so cheap lines are topped up with free spares
    (``spare_qty``) to keep stock for later projects.
    """
    need = bom.parse_bom_csv(bom_csv)
    items = await asyncio.to_thread(inventory.fetch_inventory, _client)
    return await asyncio.to_thread(bom.analyse_bom, _client, need, items, boards)


def main() -> None:
    """Run the MCP server over stdio (what Claude Code / Claude Desktop expect)."""
    mcp.run()


if __name__ == "__main__":
    main()
