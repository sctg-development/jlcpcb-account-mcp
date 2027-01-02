# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Local SQLite cache of your inventory, catalogue parts and search results.

Why it exists: the live API goes through a logged-in browser tab, so it fails
whenever the browser is closed, the session expired or JLCPCB is down. Every
successful live answer is therefore written here with its timestamp, and the
tools fall back to it (flagged ``source: "cache"`` plus ``updated_at``) when the
live call cannot be made.

Four kinds of rows, each stamped with a UTC ISO-8601 ``updated_at``:

* ``inventory`` - one row per owned part (so a single line can be refreshed alone);
* ``parts``     - one row per catalogue part (price, stock, MOQ...);
* ``searches``  - the full answer of a catalogue search, keyed by its parameters;
* ``drawings``  - the pads of one catalogue part, or null when the catalogue does not draw it.

Rows are stored as JSON blobs: the schema of the API answers changes without
notice, and a blob never needs a migration. The cache is a convenience, never a
source of truth: a corrupt or unwritable cache must not break a live call, so
write errors are swallowed by the callers in ``cached.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def default_cache_path() -> Path:
    """Location of the database; ``JLCPCB_CACHE_DIR`` overrides the per-user data folder."""
    forced = os.environ.get("JLCPCB_CACHE_DIR")
    if forced:
        return Path(forced) / "cache.sqlite3"
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "jlcpcb-account-mcp" / "cache.sqlite3"


def now_iso() -> str:
    """Current UTC time, second precision, e.g. ``2026-12-21T10:15:00+00:00``."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def search_key(**params: Any) -> str:
    """Stable key for a search: same parameters (in any order) give the same key.

    ``min_stock`` & co. are part of the key because they change which rows are kept.
    """
    canonical = json.dumps(params, sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:32]


class Cache:
    """Thread-safe key/JSON store with a per-row update date."""

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS inventory (code TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS parts     (code TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS searches  (key  TEXT PRIMARY KEY, label TEXT NOT NULL,
                                          data TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS drawings  (code TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS meta      (name TEXT PRIMARY KEY, value TEXT NOT NULL);
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_cache_path()
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: tools run in worker threads (asyncio.to_thread); _lock serialises use.
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.executescript(self._SCHEMA)

    # -- drawings --------------------------------------------------------------------------

    def save_drawings(self, drawings: dict[str, Any]) -> None:
        """Keep the pads of catalogue parts. ``None`` is kept too: "the catalogue does not draw it" is also an answer."""
        with self._lock, self._db:
            self._db.executemany("INSERT OR REPLACE INTO drawings VALUES (?, ?, ?)",
                                 [(code, json.dumps(data), now_iso()) for code, data in drawings.items()])

    def load_drawings(self, codes: set[str]) -> dict[str, Any]:
        """Drawings known for these codes. A code that was never seen is absent, which is not the same as ``None``."""
        with self._lock:
            rows = dict(self._db.execute("SELECT code, data FROM drawings").fetchall())
        return {code: json.loads(rows[code]) for code in codes if code in rows}

    # -- inventory -------------------------------------------------------------------------

    def replace_inventory(self, items: list[dict[str, Any]]) -> str:
        """Global refresh: the cache becomes exactly ``items`` (sold-out lines disappear). Returns the date."""
        stamp = now_iso()
        with self._lock, self._db:
            self._db.execute("DELETE FROM inventory")
            self._db.executemany("INSERT INTO inventory VALUES (?, ?, ?)",
                                 [(i["code"], json.dumps(i), stamp) for i in items])
            self._db.execute("INSERT OR REPLACE INTO meta VALUES ('inventory_full_refresh', ?)", (stamp,))
        return stamp

    def upsert_inventory_line(self, code: str, item: dict[str, Any] | None) -> str:
        """Line refresh: store ``item`` for ``code``, or drop the line when ``item`` is ``None``.

        ``None`` means the part is no longer in the live inventory; keeping a
        stale quantity would make a fallback answer lie.
        """
        stamp = now_iso()
        with self._lock, self._db:
            if item is None:
                self._db.execute("DELETE FROM inventory WHERE code = ?", (code,))
            else:
                self._db.execute("INSERT OR REPLACE INTO inventory VALUES (?, ?, ?)",
                                 (code, json.dumps(item), stamp))
        return stamp

    def load_inventory(self) -> tuple[list[dict[str, Any]], str | None]:
        """All cached lines and the date of the *oldest* one (the age of the weakest data), or ``([], None)``."""
        with self._lock:
            rows = self._db.execute("SELECT data, updated_at FROM inventory").fetchall()
        if not rows:
            return [], None
        return [json.loads(d) for d, _ in rows], min(u for _, u in rows)

    # -- catalogue parts ---------------------------------------------------------------------

    def put_part(self, code: str, part: dict[str, Any]) -> str:
        """Store one catalogue part (also fed by every search result). Returns the date."""
        stamp = now_iso()
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO parts VALUES (?, ?, ?)", (code, json.dumps(part), stamp))
        return stamp

    def put_parts(self, parts: list[dict[str, Any]]) -> None:
        """Bulk ``put_part`` in one transaction (a search can return hundreds of rows)."""
        stamp = now_iso()
        with self._lock, self._db:
            self._db.executemany("INSERT OR REPLACE INTO parts VALUES (?, ?, ?)",
                                 [(p["code"], json.dumps(p), stamp) for p in parts if p.get("code")])

    def part_codes(self) -> list[str]:
        """Every cached catalogue code (what a global parts refresh walks through)."""
        with self._lock:
            return [r[0] for r in self._db.execute("SELECT code FROM parts").fetchall()]

    def get_part(self, code: str) -> tuple[dict[str, Any], str] | None:
        """``(part, updated_at)`` or ``None`` when the code was never cached."""
        with self._lock:
            row = self._db.execute("SELECT data, updated_at FROM parts WHERE code = ?", (code,)).fetchone()
        return (json.loads(row[0]), row[1]) if row else None

    # -- searches ----------------------------------------------------------------------------

    def put_search(self, key: str, label: str, result: dict[str, Any]) -> str:
        """Store a whole search answer; ``label`` is a human-readable summary for ``cache_status``."""
        stamp = now_iso()
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO searches VALUES (?, ?, ?, ?)",
                             (key, label, json.dumps(result), stamp))
        return stamp

    def get_search(self, key: str) -> tuple[dict[str, Any], str] | None:
        """``(result, updated_at)`` or ``None``."""
        with self._lock:
            row = self._db.execute("SELECT data, updated_at FROM searches WHERE key = ?", (key,)).fetchone()
        return (json.loads(row[0]), row[1]) if row else None

    def list_searches(self) -> list[dict[str, str]]:
        """Cached searches (key, label, date) so an assistant can pick one to refresh."""
        with self._lock:
            rows = self._db.execute("SELECT key, label, updated_at FROM searches ORDER BY updated_at DESC").fetchall()
        return [{"key": k, "label": label, "updated_at": u} for k, label, u in rows]

    # -- reporting ---------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Row counts and dates for each kind of data (what ``cache_status`` shows)."""
        with self._lock:
            def one(sql: str) -> tuple[Any, ...]:
                return self._db.execute(sql).fetchone()
            inv = one("SELECT COUNT(*), MIN(updated_at), MAX(updated_at) FROM inventory")
            parts = one("SELECT COUNT(*), MIN(updated_at), MAX(updated_at) FROM parts")
            searches = one("SELECT COUNT(*), MIN(updated_at), MAX(updated_at) FROM searches")
            full = self._db.execute("SELECT value FROM meta WHERE name='inventory_full_refresh'").fetchone()
        return {"path": str(self.path),
                "inventory": {"lines": inv[0], "oldest": inv[1], "newest": inv[2],
                              "last_full_refresh": full[0] if full else None},
                "parts": {"count": parts[0], "oldest": parts[1], "newest": parts[2]},
                "searches": {"count": searches[0], "oldest": searches[1], "newest": searches[2]}}

    def clear(self) -> None:
        """Delete everything (tests, or the user asked to start from scratch)."""
        with self._lock, self._db:
            for table in ("inventory", "parts", "searches", "drawings", "meta"):
                self._db.execute(f"DELETE FROM {table}")
