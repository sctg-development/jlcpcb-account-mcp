"""MCP server entry point: exposes the read-only tools to an AI assistant."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import Context, FastMCP
from pydantic import BaseModel

from . import bom, catalog, datasheets, inventory, launcher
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


@mcp.tool()
async def download_datasheets(codes: list[str], directory: str) -> list[dict[str, Any]]:
    """Download the datasheet PDF of each LCSC code (``["C474881", ...]``) into ``directory``.

    Files are named ``<code>_<model>.pdf``; existing files are kept, so a re-run only fetches
    what is missing. Links come from the JLCPCB catalogue and only JLCPCB/LCSC hosts are
    contacted. Returns one entry per code: ``downloaded``, ``exists`` or ``failed`` (with reasons).
    """
    unique = list(dict.fromkeys(c.strip().upper() for c in codes if c.strip()))
    found = [(c, await asyncio.to_thread(catalog.get_part, _client, c)) for c in unique]
    results = [{"code": c, "status": "failed", "errors": ["not found in the catalogue"]} for c, p in found if p is None]
    parts = [p for _, p in found if p is not None]
    results += await asyncio.to_thread(datasheets.download_datasheets, parts, Path(directory))
    return sorted(results, key=lambda r: r["code"])


class _Consent(BaseModel):
    """Form shown to the user before a browser is started."""

    start_browser: bool = False


@mcp.tool()
def list_browsers() -> list[dict[str, str]]:
    """List the Chromium-based browsers installed on this machine (Edge incl. Canary/Beta/Dev, Chrome, Brave...).

    Each item has a ``name`` and a ``path``. Show the list to the user when several are
    installed and let them choose, then pass the chosen ``name`` to ``launch_browser``. The
    first item is the default that ``launch_browser`` uses when no browser is given.
    """
    return launcher.list_browsers()


@mcp.tool()
async def launch_browser(ctx: Context, confirmed: bool = False, browser: str | None = None) -> dict[str, Any]:
    """Start a Chromium browser (Edge, Chrome, Brave...) with the debugging port this server needs.

    Use it when another tool reports that the debugging port is unreachable. The user is
    asked for permission first (the exact command is shown); nothing starts without it. A
    dedicated profile is used, so the user must log in to jlcpcb.com once in the window
    that opens. If the client cannot show the permission form, ask the user yourself in
    the chat, then call again with ``confirmed=True``. A browser already listening on the
    port is left alone. ``browser`` is a name or path from ``list_browsers``; when several
    browsers are installed, call ``list_browsers`` and ask the user which one to use.
    """
    port = _client.port
    if await asyncio.to_thread(launcher.debug_port_answers, port):
        return {"status": "already_running", "port": port,
                "note": "Something already answers on this port; log in to jlcpcb.com there."}
    browser = launcher.find_browser(browser)
    if browser is None:
        return {"status": "no_browser", "available": launcher.list_browsers(),
                "note": "No matching Chromium-based browser; pick one from 'available' or set JLCPCB_BROWSER."}
    profile = launcher.default_profile_dir()
    command = launcher.build_command(browser, port, profile)
    if not confirmed:
        try:
            answer = await ctx.elicit("Start this browser with the DevTools port open on localhost?\n"
                                      + " ".join(command), _Consent)
            confirmed = answer.action == "accept" and answer.data.start_browser
        except Exception:  # client without elicitation support
            return {"status": "needs_confirmation", "command": command,
                    "note": "Ask the user, then call launch_browser(confirmed=True)."}
    if not confirmed:
        return {"status": "declined", "command": command}
    profile.mkdir(parents=True, exist_ok=True)
    launcher.seed_profile(profile)
    try:
        await asyncio.to_thread(launcher.start_browser, command, port)
    except TimeoutError as exc:
        return {"status": "timeout", "note": str(exc), "command": command}
    return {"status": "started", "port": port, "profile": str(profile),
            "note": "Log in to jlcpcb.com in the new window (once), then retry the failed call."}


def main() -> None:
    """Run the MCP server over stdio (what Claude Code / Claude Desktop expect)."""
    mcp.run()


if __name__ == "__main__":
    main()
