"""MCP server entry point: exposes the tools to an AI assistant.

Most tools only read. Those that change the account (parts cart, projects) or start a browser show the
user what they will do and wait for an approval; none can order or pay.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import Context, FastMCP
from pydantic import BaseModel

from . import bom, cached, cart, catalog, datasheets, dfm, inventory, launcher, local_files, projects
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
    # Said plainly: "done" over a refused request would let the user believe that the cart is ready.
    added = [r["status"] == "added" for r in results]
    status = "done" if all(added) else "partial" if any(added) else "failed"
    return {"status": status, "results": results, "skipped": plan["skipped"],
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

    only_missing: subtract what you already own in "My Inventory" (default). spares: take the
    parts that do not change the price of a line (billed in whole cents), as ``check_bom`` does. For boards assembled by
    JLCPCB prefer ``cart_from_project``, which counts the losses of its machines. Same consent flow and
    caveats as ``add_to_cart``: the user approves the exact list; nothing is ordered or paid.
    """
    inv = await asyncio.to_thread(cached.get_inventory, _client, _cache(), use_cache)
    owned = {i["code"]: i["quantity"] for i in inv["items"]}
    lookup = _part_lookup(use_cache, {})
    wanted = await asyncio.to_thread(cart.bom_wanted, bom_csv, boards, owned, only_missing, spares, lookup)
    plan = await asyncio.to_thread(cart.plan_lines, lookup, wanted)
    return await _commit_cart(ctx, plan, confirmed)


@mcp.tool()
async def cart_from_project(ctx: Context, project_id: str, boards: int, gerber_file_id: str = "",
                            confirmed: bool = False) -> dict[str, Any]:
    """Fill the parts cart with what is MISSING to have ``boards`` boards of a project assembled by JLCPCB.

    Reads the BOM attached to the Gerber file of the project (``gerber_file_id`` when there are several). The quantities are
    those JLCPCB requires, losses of its machines included. Your stock and the present cart are subtracted, then each
    line is filled with the spare parts that do not change its price (a line is billed in whole cents, rounded up).

    Ask the user for the number of boards, do not guess it. Always live data, never the cache: an old stock would buy
    too much. The plan gives ``lines`` (to buy), ``covered`` (enough in stock), ``skipped`` (JLCPCB is short, or
    does not sell the part any more, with the ``alternative`` it proposes) and
    ``unmatched`` (BOM lines without a part). Tell the user about the last two: the boards cannot be complete without them.
    Same consent flow as ``add_to_cart``; nothing is ordered or paid. Then look at ``view_cart``.
    """
    if boards < 1:
        raise ValueError("boards must be 1 or more")
    gerber = (await asyncio.to_thread(dfm.plan, _client, project_id, gerber_file_id))["gerber"]
    bill = await asyncio.to_thread(cart.project_need, _client, gerber["id"], boards)
    if not bill["need"]:
        raise ValueError("No matched BOM on this Gerber file: attach one with upload_project_files, or wait for its analysis")
    owned = {i["code"]: i["quantity"] for i in await asyncio.to_thread(inventory.fetch_inventory, _client)}
    waiting: dict[str, int] = {}
    for line in (await asyncio.to_thread(cart.view_cart, _client))["lines"]:
        waiting[line["code"]] = waiting.get(line["code"], 0) + line["quantity"]
    plan = await asyncio.to_thread(cart.plan_project, bill["need"], owned, waiting, lambda code: catalog.get_part(_client, code))
    return await _commit_cart(ctx, {"boards": boards, **plan, "unmatched": bill["unmatched"]}, confirmed)


class _ProjectConsent(BaseModel):
    """Form shown before a project is created or changed."""

    apply_change: bool = False


class _UploadConsent(BaseModel):
    """Form shown before files leave the computer."""

    send_these_files: bool = False


class _DeleteConsent(BaseModel):
    """Form shown before a deletion. Typing the name cannot be done by reflex, unlike ticking a box."""

    type_the_project_name_to_delete_it: str = ""


async def _ask(ctx: Context, message: str, form: type[BaseModel]) -> Any:
    """Show ``form``. Returns its only value, ``False`` when declined, ``None`` when the client has no forms."""
    try:
        answer = await ctx.elicit(message, form)
    except Exception:  # client without elicitation support
        return None
    if answer.action != "accept":
        return False
    return next(iter(answer.data.model_dump().values()))


async def _approve_code(ctx: Context, plan: dict[str, Any], given: str | None, message: str,
                        form: type[BaseModel], expected: Any) -> dict[str, Any] | None:
    """Approval of an upload or a deletion. ``None`` = approved, otherwise the answer to return.

    ``given`` is the code of a plan already shown by a client without forms. It is compared with the
    present plan, so an approval is worth nothing for another file, project or content.
    """
    if given is not None:
        if given == plan["confirmation_code"]:
            return None
        return {"status": "needs_confirmation", **plan,
                "note": "The code does not match: the content is not the one that was shown. Show this plan again."}
    answer = await _ask(ctx, message, form)
    if answer is None:
        return {"status": "needs_confirmation", **plan,
                "note": "Show ALL of this plan to the user. Only after an explicit yes, call again with "
                        "confirmation_code set to the code above."}
    if answer is False or answer != expected:
        return {"status": "declined", **{k: v for k, v in plan.items() if k != "confirmation_code"}}
    return None


@mcp.tool()
async def list_projects(name_contains: str = "") -> list[dict[str, Any]]:
    """List your JLCPCB projects, archived ones included: id, name, description, permission. Read-only.

    The other project tools need the ``id``: a name is not enough, since two projects may share it.
    """
    return await asyncio.to_thread(projects.list_projects, _client, name_contains)


@mcp.tool()
async def project_details(project_id: str) -> dict[str, Any]:
    """Show one project: files (Gerber with or without BOM and CPL, documents, 3D and CNC files) and parts. Read-only.

    ``parts`` and ``other_parts`` are the lists "Bill of Materials" and "Component Placements" of the website.
    """
    return await asyncio.to_thread(projects.project_details, _client, project_id)


@mcp.tool()
async def create_project(ctx: Context, name: str, description: str = "", confirmed: bool = False) -> dict[str, Any]:
    """Create a JLCPCB project (a folder for files; nothing is ordered). WRITES to your account.

    The user approves the name first. If the client cannot show the form you get ``needs_confirmation``:
    ask the user, then call again with ``confirmed=True``. A name already used is refused. When the
    status is ``unknown``, do not call again: look with ``list_projects``.
    """
    plan = await asyncio.to_thread(projects.plan_create, _client, name, description)
    return await _apply_change(ctx, plan, confirmed, f'Create the JLCPCB project "{plan["name"]}"?',
                               projects.create_project)


@mcp.tool()
async def update_project(ctx: Context, project_id: str, name: str | None = None, description: str | None = None,
                         archived: bool | None = None, confirmed: bool = False) -> dict[str, Any]:
    """Rename a JLCPCB project, change its description, archive it or make it active. WRITES to your account.

    Give only what must change; the rest is kept. The user approves the values before and after. Same
    ``confirmed`` and ``unknown`` rules as ``create_project``.
    """
    plan = await asyncio.to_thread(projects.plan_update, _client, project_id, name, description, archived)
    if not plan["changes"]:
        return {"status": "nothing_to_change", **plan}
    lines = "\n".join(f"{k}: {old!r} -> {new!r}" for k, (old, new) in plan["changes"].items())
    return await _apply_change(ctx, plan, confirmed,
                               f'Change the JLCPCB project "{plan["project"]["name"]}"?\n{lines}',
                               projects.update_project)


async def _apply_change(ctx: Context, plan: dict[str, Any], confirmed: bool, message: str, apply: Any) -> dict[str, Any]:
    """Shared tail of the creation and of the update, which can both be undone: consent, then write."""
    if not confirmed:
        answer = await _ask(ctx, message, _ProjectConsent)
        if answer is None:
            return {"status": "needs_confirmation", **plan,
                    "note": "Show this plan to the user, then call again with confirmed=True."}
        if not answer:
            return {"status": "declined", **plan}
    return await asyncio.to_thread(apply, _client, plan)


def _upload_message(plan: dict[str, Any]) -> str:
    """Text of the upload form: every file with its size and content, and where it goes."""
    lines = "\n".join(f"- {f['kind']}: {f['path']} ({f['size_bytes']} bytes)" + (f"\n  {f['detail']}" if f["detail"] else "")
                      for f in plan["files"])
    return (f'These files leave this computer for the servers of JLCPCB, project "{plan["project"]["name"]}" '
            f"(id {plan['project']['id']}). Nothing is ordered.\n{lines}")


@mcp.tool()
async def upload_project_files(ctx: Context, project_id: str, gerber: str | None = None, bom: str | None = None,
                               cpl: str | None = None, documents: list[str] | None = None,
                               gerber_file_id: str | None = None,
                               confirmation_code: str | None = None) -> dict[str, Any]:
    """Send files of this computer to a JLCPCB project. WRITES to your account; never starts an order.

    Give only files that the user has named, by full path. ``gerber``: .zip or .rar. ``bom`` and ``cpl``
    (placement file): .csv, .xls or .xlsx, always together, with ``gerber`` or on a Gerber already in the
    project (``gerber_file_id``, from ``project_details``). ``documents``: up to 10 .pdf, .xls, .xlsx,
    .zip or .rar, also the way to store a BOM alone. 50 MiB and a 50-character name at most. For a
    picture use ``set_project_image``.

    The user approves the exact files first. If the client cannot show the form you get
    ``needs_confirmation``: show the whole plan, then call again with its ``confirmation_code``.
    ``partial`` or ``unknown``: do not send again, look with ``project_details``.
    """
    named = [(gerber, "gerber"), (bom, "bom"), (cpl, "cpl")] + [(d, "document") for d in documents or []]
    files = await asyncio.to_thread(lambda: [local_files.read(path, kind) for path, kind in named if path])
    one = {f.kind: f for f in files if f.kind != "document"}
    plan = await asyncio.to_thread(projects.plan_upload, _client, project_id, one.get("gerber"), one.get("bom"),
                                   one.get("cpl"), [f for f in files if f.kind == "document"], gerber_file_id)
    stop = await _approve_code(ctx, plan, confirmation_code, _upload_message(plan), _UploadConsent, True)
    return stop or await asyncio.to_thread(projects.upload_files, _client, plan, files)


@mcp.tool()
async def set_project_image(ctx: Context, project_id: str, image: str,
                            confirmation_code: str | None = None) -> dict[str, Any]:
    """Set the picture shown on the card of a JLCPCB project (.png or .jpg, 2 MiB at most, full path).

    WRITES to your account and replaces the present picture. Same approval as ``upload_project_files``.
    """
    file = await asyncio.to_thread(local_files.read, image, "image")
    plan = await asyncio.to_thread(projects.plan_image, _client, project_id, file)
    message = _upload_message(plan)
    if plan["project"]["has_image"]:
        message += "\nThe present picture of the project is replaced."
    stop = await _approve_code(ctx, plan, confirmation_code, message, _UploadConsent, True)
    return stop or await asyncio.to_thread(projects.set_image, _client, plan, file)


@mcp.tool()
async def add_project_parts(ctx: Context, project_id: str, bom_csv: str = "", boards: int = 1,
                            other_parts: list[dict[str, Any]] | None = None, confirmed: bool = False) -> dict[str, Any]:
    """Fill the "Components" tab of a JLCPCB project. WRITES to your account; no cart, no order.

    Attaching a BOM file with ``upload_project_files`` does not fill this tab. ``bom_csv``: CSV text with an LCSC column,
    for the list "Bill of Materials"; quantities are multiplied by ``boards``. ``other_parts``: parts bought
    elsewhere, for the list the website calls "Component Placements" (it holds no position); each is
    ``{"name", "number", "manufacturer", "quantity", "note"}``, only ``name`` is needed. A part already listed is left as it is.
    Same ``confirmed`` rule as ``create_project``. ``partial``: ``missing`` names the parts not seen afterwards.
    """
    if boards < 1:
        raise ValueError("boards must be 1 or more")
    need = {code: q * boards for code, q in bom.parse_bom_csv(bom_csv).items()} if bom_csv.strip() else {}
    plan = await asyncio.to_thread(projects.plan_parts, _client, project_id, need, other_parts)
    if not plan["parts"] and not plan["other_parts"]:
        return {"status": "nothing_to_add", **plan}
    lines = "\n".join([f"{q} x {code}" for code, q in plan["parts"].items()]
                      + [f"{p['quantity']} x {p['name']} {p['number']}".rstrip() for p in plan["other_parts"]])
    return await _apply_change(ctx, plan, confirmed,
                               f'Add these parts to the lists of the JLCPCB project "{plan["project"]["name"]}"?\n{lines}',
                               projects.add_parts)


@mcp.tool()
async def gerber_dfm_report(ctx: Context, project_id: str = "", gerber_file_id: str = "", record_id: str = "",
                            save_to: str = "", confirmed: bool = False) -> dict[str, Any]:
    """Check a Gerber file as JLCPCB reads it: layers recognised, board measured, and its DFM opinion. No order.

    First call: ``project_id`` (and ``gerber_file_id`` from ``project_details`` when there are several). It COPIES the file
    to jlcdfm.com, the analysis tool of JLCPCB, so it needs the user's agreement (same ``confirmed`` rule as
    ``create_project``), and takes about a minute. Then use the ``record_id`` of the answer: it reads the same
    analysis again without a new copy, also after ``pending``. ``save_to`` (existing folder, full path): saves the pictures
    of both sides and all the places found.

    Tell the user about ``layers.problems`` first: a file ignored or misread is worse than any remark. In ``findings``,
    ``total`` is the real count and ``errors`` / ``warnings`` cover the 50 worst places of each layer (all of them if
    ``levels_complete``). The rules are cautious: compare ``limits_mm`` with the design before changing it.
    """
    folder = Path(save_to).expanduser() if save_to else None
    if folder and not (folder.is_absolute() and folder.is_dir()):
        raise ValueError("save_to must be the full path of an existing folder")
    if not record_id:
        if not project_id:
            raise ValueError("Give project_id, or the record_id of an earlier report")
        plan = await asyncio.to_thread(dfm.plan, _client, project_id, gerber_file_id)
        return await _apply_change(
            ctx, plan, confirmed, f'Copy "{plan["gerber"]["name"]}" (project "{plan["project"]["name"]}") to jlcdfm.com, the '
            "analysis tool of JLCPCB, to get its DFM report? Nothing is ordered.",
            lambda client, chosen: dfm.analyse(client, chosen, folder))
    return await asyncio.to_thread(dfm.read, _client, record_id, folder)


@mcp.tool()
async def delete_project(ctx: Context, project_id: str, confirmation_code: str | None = None) -> dict[str, Any]:
    """Delete ONE JLCPCB project and its files FOR GOOD, by its id. It cannot be undone.

    Use it only when the user asked to delete this very project; to put it aside, prefer
    ``update_project(archived=True)``. The user sees the content and types the name. If the client
    cannot show the form you get ``needs_confirmation``: show the name and ALL the files, and only after an
    explicit yes call again with the ``confirmation_code``. An active project is archived first, as on
    the website.
    """
    plan = await asyncio.to_thread(projects.plan_delete, _client, project_id)
    name = plan["project"]["name"]
    content = "\n".join(f"- {f['name']} ({f['type']})" for f in plan["files"]) or "- no file"
    content += f"\n- {len(plan['parts'])} catalogue part(s) and {len(plan['other_parts'])} other part(s) in its lists"
    message = (f'Delete the JLCPCB project "{name}" (id {project_id}) for good?\n{content}\n{plan["warning"]}')
    stop = await _approve_code(ctx, plan, confirmation_code, message, _DeleteConsent, name)
    return stop or await asyncio.to_thread(projects.delete_project, _client, plan)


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
