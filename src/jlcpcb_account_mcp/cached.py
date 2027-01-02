# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Live-first access to inventory / catalogue with the local cache as a fallback.

Policy (kept in one place so every tool behaves the same):

1. Try the live API. On success, write the answer to the cache and return it
   with ``source: "live"``.
2. If the live call cannot be made (browser closed, session expired, JLCPCB
   error), return the cached copy with ``source: "cache"``, its ``updated_at``
   and the ``live_error`` so the user knows how old the data is and why.
3. If there is no cached copy either, re-raise the live error.

``use_cache="only"`` skips step 1 (offline work, or sparing JLCPCB's servers);
``use_cache="never"`` disables step 2 (the caller insists on fresh data).
Logic errors (``ValueError``...) are never treated as "network trouble": they
propagate, otherwise a bug would silently be masked by stale data.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable

from websockets.exceptions import WebSocketException

from . import catalog, inventory
from .cache import Cache, now_iso, search_key
from .client import JlcError

# Everything that means "the live service is unreachable or unhappy", not "the code is wrong".
LIVE_FAILURES = (JlcError, OSError, WebSocketException, json.JSONDecodeError)


def _safe(write: Callable[[], Any]) -> None:
    """Run a cache write; a broken cache (disk full, locked file) must never fail a live answer."""
    try:
        write()
    except sqlite3.Error:
        pass


def _describe(exc: Exception) -> str:
    """Short text of an error for the answer. The class name tells a closed browser from a refusal of the API."""
    return f"{type(exc).__name__}: {exc}"


# -- inventory ---------------------------------------------------------------------------------

def get_inventory(client: catalog._Poster, cache: Cache, use_cache: str = "fallback") -> dict[str, Any]:
    """Return ``{items, source, updated_at[, live_error]}`` following the module policy."""
    error = None
    if use_cache != "only":
        try:
            items = inventory.fetch_inventory(client)
        except LIVE_FAILURES as exc:
            if use_cache == "never":
                raise
            error = exc
        else:
            # Taken here and not from the write: when the cache is broken, the live answer still has its date.
            stamp = now_iso()
            _safe(lambda: cache.replace_inventory(items))
            return {"items": items, "source": "live", "updated_at": stamp}
    items, stamp = cache.load_inventory()
    # No date means no line at all: nothing was ever stored, or the last full refresh found an empty inventory.
    if stamp is None:
        if error:
            raise error
        raise LookupError("The inventory cache is empty: run refresh_cache first.")
    result = {"items": items, "source": "cache", "updated_at": stamp}
    if error:
        result["live_error"] = _describe(error)
    return result


def refresh_inventory_lines(client: catalog._Poster, cache: Cache, codes: list[str]) -> list[dict[str, Any]]:
    """Refresh single inventory lines. A code absent from the live inventory is removed from the cache."""
    report = []
    for code in codes:
        # The keyword only narrows the answer of the site: keep the line that has exactly this code.
        live = [i for i in inventory.fetch_inventory(client, keyword=code) if i["code"] == code]
        stamp = cache.upsert_inventory_line(code, live[0] if live else None)
        report.append({"code": code, "status": "updated" if live else "not_in_inventory", "updated_at": stamp,
                       "quantity": live[0]["quantity"] if live else 0})
    return report


# -- catalogue ---------------------------------------------------------------------------------

def get_part(client: catalog._Poster, cache: Cache, code: str, use_cache: str = "fallback") -> dict[str, Any]:
    """Return ``{part, source, updated_at[, live_error]}``; ``part`` is ``None`` for an unknown code."""
    error = None
    if use_cache != "only":
        try:
            part = catalog.get_part(client, code)
        except LIVE_FAILURES as exc:
            if use_cache == "never":
                raise
            error = exc
        else:
            stamp = now_iso()
            # Nothing to store for an unknown code. A copy made when the code was still listed stays, with its old date.
            if part:
                _safe(lambda: cache.put_part(code, part))
            return {"part": part, "source": "live", "updated_at": stamp}
    hit = cache.get_part(code)
    if hit is None:
        if error:
            # Not an error here, unlike the two other kinds of data: "unknown part" is a normal answer. The missing
            # date tells that no copy was found.
            raise error
        return {"part": None, "source": "cache", "updated_at": None}
    result = {"part": hit[0], "source": "cache", "updated_at": hit[1]}
    if error:
        result["live_error"] = _describe(error)
    return result


def search(client: catalog._Poster, cache: Cache, keyword: str, use_cache: str = "fallback",
           **options: Any) -> dict[str, Any]:
    """Catalogue search with the same live/cache policy. ``options`` are ``catalog.search_parts`` arguments.

    The cached answer is looked up by the *exact* parameters, so a cached
    "1k 0603" never answers a "10k 0603" query.
    """
    params = {"keyword": keyword, **options}
    key = search_key(**params)
    # What a person reads in the list of the cached searches. Options without a value would only make it longer.
    label = " ".join(str(v) for v in params.values() if v not in (None, "", {}, False))
    error = None
    if use_cache != "only":
        try:
            result = catalog.search_parts(client, keyword, **options)
        except LIVE_FAILURES as exc:
            if use_cache == "never":
                raise
            error = exc
        else:
            # Each part found can then answer `get_part` when the browser is closed.
            _safe(lambda: cache.put_parts(result["matches"]))
            _safe(lambda: cache.put_search(key, label, {"params": params, "result": result}))
            return {**result, "source": "live", "updated_at": now_iso(), "search_key": key}
    hit = cache.get_search(key)
    if hit is None:
        if error:
            raise error
        raise LookupError("No cached answer for this exact search: run it once while online.")
    result = {**hit[0]["result"], "source": "cache", "updated_at": hit[1], "search_key": key}
    if error:
        result["live_error"] = _describe(error)
    return result


def refresh_searches(client: catalog._Poster, cache: Cache, keys: list[str] | None) -> list[dict[str, Any]]:
    """Re-run cached searches (all of them when ``keys`` is ``None``) to renew their rows and date."""
    report = []
    for entry in cache.list_searches():
        if keys is not None and entry["key"] not in keys:
            continue
        stored = cache.get_search(entry["key"])
        if stored is None:  # deleted between list and get: nothing to refresh
            continue
        params = dict(stored[0]["params"])
        # "never": an old copy given back here would look like a successful refresh.
        answer = search(client, cache, params.pop("keyword"), use_cache="never", **params)
        report.append({"key": entry["key"], "label": entry["label"], "updated_at": answer["updated_at"],
                       "matches": len(answer["matches"])})
    return report


def refresh_parts(client: catalog._Poster, cache: Cache, codes: list[str]) -> list[dict[str, Any]]:
    """Refresh catalogue parts one by one (live, no fallback: the point is to renew them)."""
    report = []
    for code in codes:
        answer = get_part(client, cache, code, use_cache="never")
        report.append({"code": code, "status": "updated" if answer["part"] else "not_in_catalogue",
                       "updated_at": answer["updated_at"]})
    return report
