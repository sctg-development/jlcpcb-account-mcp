"""MCP server entry point: exposes the read-only tools to an AI assistant."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import Context, FastMCP
from pydantic import BaseModel

from . import bom, cached, cart, catalog, datasheets, inventory, launcher
from .cache import Cache
from .client import JlcClient

mcp = FastMCP("jlcpcb-account")
# One shared client: its lock serialises and throttles every call to JLCPCB.
_client = JlcClient(port=int(os.environ.get("JLCPCB_CDP_PORT", "9222")))
_cache_instance: Cache | None = None

def _cache() -> Cache:
    """Open the cache on first use, so merely importing this module never touches the disk."""
    global _cache_instance
    if _cache_instance is None:
        _cache_instance = Cache()
    return _cache_instance


def _part_lookup(use_cache: str, stale: dict[str, str]):
    """Build a ``code -> part`` lookup for bulk tools; parts served from the cache are noted in ``stale``."""
    def lookup(code: str) -> dict[str, Any] | None:
        answer = cached.get_part(_client, _cache(), code, use_cache)
        if answer["source"] == "cache" and answer["part"]:
            stale[code] = answer["updated_at"]
        return answer["part"]
    return lookup


@mcp.tool()
async def my_inventory(query: str = "", min_quantity: int = 1, use_cache: str = "fallback") -> dict[str, Any]:
    """List the parts you own in your JLCPCB "My Inventory".

    ``query`` filters (case-insensitive) on code, model, package, brand or category.
    ``quantity`` is your physical stock. Use this BEFORE proposing a purchase.
    Returns ``{items, source, updated_at}``; ``source`` is "cache" when JLCPCB was unreachable.
    """
    answer = await asyncio.to_thread(cached.get_inventory, _client, _cache(), use_cache)
    q = query.lower()
    answer["items"] = [i for i in answer["items"] if i["quantity"] >= min_quantity
                       and (not q or q in " ".join(str(v) for v in i.values()).lower())]
    return answer


@mcp.tool()
async def search_catalogue(keyword: str, package: str | None = None, type_contains: str | None = None,
                           attributes: dict[str, str] | None = None, min_stock: int = 1,
                           basic_only: bool = False, channel: str = "stock",
                           mark_owned: bool = True, use_cache: str = "fallback") -> dict[str, Any]:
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
    use_cache: "fallback" (default) = live data, local cache only if JLCPCB is unreachable;
    "only" = cache only, no network; "never" = live only, fail rather than use the cache.
    Cached answers carry ``source: "cache"`` and ``updated_at``.
    The cache is keyed by the exact search parameters.
    """
    result = await asyncio.to_thread(cached.search, _client, _cache(), keyword, use_cache, package=package,
                                     type_contains=type_contains, attributes=attributes,
                                     min_stock=min_stock, basic_only=basic_only, channel=channel)
    if mark_owned:
        try:
            inv = await asyncio.to_thread(cached.get_inventory, _client, _cache(), use_cache)
        except (*cached.LIVE_FAILURES, LookupError) as exc:
            # The search itself succeeded: do not lose it because ownership is unknown.
            result["inventory_source"] = {"source": "unavailable", "error": str(exc)}
            return result
        owned = {i["code"]: i["quantity"] for i in inv["items"]}
        for part in result["matches"]:
            part["owned_quantity"] = owned.get(part["code"], 0)
        result["inventory_source"] = {"source": inv["source"], "updated_at": inv["updated_at"]}
    return result


@mcp.tool()
async def get_part(code: str, use_cache: str = "fallback") -> dict[str, Any]:
    """Full catalogue details (stock, price tiers, MOQ, attributes) for one LCSC code like "C105637".

    Returns ``{part, source, updated_at}``; ``part`` is null for an unknown code.
    use_cache: "fallback" (default) = live data, local cache only if JLCPCB is unreachable;
    "only" = cache only, no network; "never" = live only, fail rather than use the cache.
    Cached answers carry ``source: "cache"`` and ``updated_at``.
    """
    return await asyncio.to_thread(cached.get_part, _client, _cache(), code.strip().upper(), use_cache)


@mcp.tool()
async def inventory_value(use_cache: str = "fallback") -> dict[str, Any]:
    """Estimate the replacement value of your inventory at current catalogue prices (USD).

    ``stale_parts`` lists the codes priced from the cache (code -> date of that price).
    use_cache: "fallback" (default) = live data, local cache only if JLCPCB is unreachable;
    "only" = cache only, no network; "never" = live only, fail rather than use the cache.
    Cached answers carry ``source: "cache"`` and ``updated_at``.
    """
    inv = await asyncio.to_thread(cached.get_inventory, _client, _cache(), use_cache)
    stale: dict[str, str] = {}
    result = await asyncio.to_thread(inventory.value_inventory, _client, inv["items"], _part_lookup(use_cache, stale))
    return {**result, "inventory_source": inv["source"], "inventory_updated_at": inv["updated_at"],
            "stale_parts": stale}


@mcp.tool()
async def check_bom(bom_csv: str, boards: int = 1, use_cache: str = "fallback") -> dict[str, Any]:
    """Compare a BOM (CSV text with an LCSC part-number column) with your inventory.

    Returns per line: required, owned, missing, catalogue stock, and the cost to buy the gap.
    JLCPCB bills at least 0.01 USD per line, so cheap lines are topped up with free spares
    (``spare_qty``) to keep stock for later projects.
    ``stale_parts`` lists the codes priced from the cache (code -> date of that price).
    use_cache: "fallback" (default) = live data, local cache only if JLCPCB is unreachable;
    "only" = cache only, no network; "never" = live only, fail rather than use the cache.
    Cached answers carry ``source: "cache"`` and ``updated_at``.
    """
    need = bom.parse_bom_csv(bom_csv)
    inv = await asyncio.to_thread(cached.get_inventory, _client, _cache(), use_cache)
    stale: dict[str, str] = {}
    result = await asyncio.to_thread(bom.analyse_bom, _client, need, inv["items"], boards,
                                     _part_lookup(use_cache, stale))
    return {**result, "inventory_source": inv["source"], "inventory_updated_at": inv["updated_at"],
            "stale_parts": stale}


@mcp.tool()
async def refresh_cache(scope: str = "all", codes: list[str] | None = None) -> dict[str, Any]:
    """Renew the local cache from JLCPCB (needs the debugging browser), globally or line by line.

    scope: "inventory" | "parts" | "searches" | "all" (inventory + parts of owned and cached codes).
    codes: LCSC codes (``["C9196", ...]``). Without ``codes`` the refresh is GLOBAL (whole
    inventory in one pass, every cached part, every cached search: it can take a while, calls
    are throttled). With ``codes`` only those lines are renewed: for "inventory" one lookup
    per code (a code no longer owned is dropped), for "parts" one catalogue lookup per code.
    Each renewed row gets a new ``updated_at``; see ``cache_status``.
    """
    if scope not in ("inventory", "parts", "searches", "all"):
        raise ValueError('scope must be "inventory", "parts", "searches" or "all"')
    cache = _cache()
    wanted = list(dict.fromkeys(c.strip().upper() for c in codes or [] if c.strip()))
    report: dict[str, Any] = {}
    if scope in ("inventory", "all"):
        if wanted:
            report["inventory"] = await asyncio.to_thread(cached.refresh_inventory_lines, _client, cache, wanted)
        else:
            inv = await asyncio.to_thread(cached.get_inventory, _client, cache, "never")
            report["inventory"] = {"lines": len(inv["items"]), "updated_at": inv["updated_at"]}
    if scope in ("parts", "all"):
        targets = wanted
        if not targets:  # global: every part we already know about, owned ones included
            known = {i["code"] for i in cache.load_inventory()[0]}
            known |= set(cache.part_codes())
            targets = sorted(known)
        report["parts"] = await asyncio.to_thread(cached.refresh_parts, _client, cache, targets)
    if scope in ("searches", "all") and not wanted:
        report["searches"] = await asyncio.to_thread(cached.refresh_searches, _client, cache, None)
    return report


@mcp.tool()
def cache_status() -> dict[str, Any]:
    """Where the local cache lives, what it holds and how old it is (oldest/newest ``updated_at`` per kind).

    ``searches`` lists every cached search with its key, so you can see what works offline.
    """
    return {**_cache().status(), "cached_searches": _cache().list_searches()}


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


class _CartConsent(BaseModel):
    """Form shown before anything is written to the JLCPCB cart."""

    add_to_cart: bool = False


async def _ask_cart_consent(ctx: Context, plan: dict[str, Any]) -> bool | None:
    """Ask the user to approve a cart plan. ``None`` = the client cannot show the form."""
    summary = "\n".join(f"{l['quantity']} x {l['code']} {l['model']}" for l in plan["lines"][:40])
    more = f"\n... and {len(plan['lines']) - 40} more" if len(plan["lines"]) > 40 else ""
    try:
        answer = await ctx.elicit(f"Add {len(plan['lines'])} lines (about {plan['estimated_total_usd']} USD) to "
                                  f"your JLCPCB cart? Nothing is ordered or paid.\n{summary}{more}", _CartConsent)
    except Exception:  # client without elicitation support
        return None
    return answer.action == "accept" and answer.data.add_to_cart


async def _commit_cart(ctx: Context, plan: dict[str, Any], confirmed: bool) -> dict[str, Any]:
    """Shared tail of the cart tools: show the plan, get consent, write, then re-read the cart."""
    if not plan["lines"]:
        return {"status": "nothing_to_add", **plan}
    if not confirmed:
        consent = await _ask_cart_consent(ctx, plan)
        if consent is None:
            return {"status": "needs_confirmation", **plan,
                    "note": "Show this plan to the user, then call again with confirmed=True."}
        if not consent:
            return {"status": "declined", **plan}
    results = await asyncio.to_thread(cart.add_lines, _client, plan["lines"])
    return {"status": "done", "results": results, "skipped": plan["skipped"],
            "cart": await asyncio.to_thread(cart.view_cart, _client)}


@mcp.tool()
async def view_cart() -> dict[str, Any]:
    """Show the lines currently in your JLCPCB parts cart (code, quantity, prices, total). Read-only."""
    return await asyncio.to_thread(cart.view_cart, _client)


@mcp.tool()
async def saved_lists(list_name: str | None = None) -> dict[str, Any]:
    """Read-only: your "My Saved Lists" names, plus the raw items of ``list_name`` when given.

    Items are returned as JLCPCB sends them (the author's lists were all empty, so the fields
    are unverified). Nothing here changes your account.
    """
    names = await asyncio.to_thread(cart.saved_lists, _client)
    items = await asyncio.to_thread(cart.saved_list_items, _client, list_name) if list_name else None
    return {"lists": names, "items": items}


@mcp.tool()
async def add_to_cart(ctx: Context, items: dict[str, int], confirmed: bool = False,
                      use_cache: str = "fallback") -> dict[str, Any]:
    """Add parts to your JLCPCB parts cart: ``items`` maps LCSC codes to quantities, e.g. ``{"C9196": 10}``.

    This WRITES to your account (cart only: nothing is ordered or paid) so the user is asked to
    approve the exact list first. Quantities are raised to the MOQ; codes unknown or short of
    stock are returned in ``skipped``. If the client cannot show the form you get
    ``needs_confirmation`` with the plan: ask the user, then call again with ``confirmed=True``.
    JLCPCB may merge with a line already in the cart: check ``view_cart`` afterwards.
    """
    stale: dict[str, str] = {}
    plan = await asyncio.to_thread(cart.plan_lines, _part_lookup(use_cache, stale),
                                   {c.strip().upper(): q for c, q in items.items() if q > 0})
    return await _commit_cart(ctx, plan, confirmed)


@mcp.tool()
async def cart_from_bom(ctx: Context, bom_csv: str, boards: int = 1, only_missing: bool = True,
                        spares: bool = True, confirmed: bool = False,
                        use_cache: str = "fallback") -> dict[str, Any]:
    """Create a parts cart from a BOM (CSV text with an LCSC column, e.g. a KiCad export).

    only_missing: subtract what you already own in "My Inventory" (default). spares: top cheap
    lines up to the 0.01 USD billing minimum, as ``check_bom`` does. Same consent flow and
    caveats as ``add_to_cart``: the user approves the exact list; nothing is ordered or paid.
    """
    inv = await asyncio.to_thread(cached.get_inventory, _client, _cache(), use_cache)
    owned = {i["code"]: i["quantity"] for i in inv["items"]}
    lookup = _part_lookup(use_cache, {})
    wanted = await asyncio.to_thread(cart.bom_wanted, bom_csv, boards, owned, only_missing, spares, lookup)
    plan = await asyncio.to_thread(cart.plan_lines, lookup, wanted)
    return await _commit_cart(ctx, plan, confirmed)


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
