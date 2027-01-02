# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Past orders of the user: list them, and download again the production files that were sent with them.

Read only: nothing here cancels, repeats or pays an order. The website answers with postal addresses, telephone numbers
and amounts together with the orders. They are dropped here, before the answer reaches the assistant: finding the files
of a board never needs them.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from .client import BATCH_ORDERS_PATH, ORDER_BATCHES_PATH, JlcClient

# Number of batches asked at once: the value used by the website.
PAGE_ROWS = 15
ORDERS_PAGE = "user-center/orders/"
# Types a number in the search box of the page and presses its button. Vue only sees a value set by the original setter
# followed by an event.
SEARCH = """(() => {
  const box = [...document.querySelectorAll('input')].find(e => /Order #/.test(e.placeholder));
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(box, %s);
  box.dispatchEvent(new Event('input', {bubbles: true}));
  box.closest('.el-input').querySelector('.search-txt-btn').click();
})()"""
# Field of the website that holds the link of a file -> word added to the name of the saved file. Boards have the first
# one, assemblies the two others.
FILE_LINKS = {"orderFileUrl": "gerber", "bomFileUrl": "bom", "coordinateFileUrl": "placement"}


def _date(milliseconds: int | None) -> str | None:
    """Day of a date of the website, in UTC: the day is enough to recognise an order."""
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).date().isoformat() if milliseconds else None


def list_batches(client: JlcClient) -> list[dict[str, Any]]:
    """Every batch of the account, newest first: ``{batch, date, status, orders: [{order, type, status}]}``.

    A batch is one payment, with one or several boards and assemblies.
    """
    found: list[dict[str, Any]] = []
    page, pages = 1, 1
    while page <= pages:
        data = client.post(ORDER_BATCHES_PATH, {"fromType": 3, "orderBusinessSystemType": "0", "currentPage": page,
                                                "pageRows": PAGE_ROWS})
        for batch in data.get("list") or []:
            orders = (batch.get("payUnionSecondVO") or {}).get("orderInfoVOList") or []
            found.append({"batch": batch["batchNum"], "date": _date(batch.get("batchCreateTime")), "status": batch.get("batchStatus"),
                          "orders": [{"order": o["orderCode"], "type": o.get("orderType"), "status": o.get("orderStatus")}
                                     for o in orders]})
        pages, page = data.get("pages") or 1, page + 1
    return found


def order_code(name: str) -> str:
    """``Y1-1234567A`` -> ``Y1``. The website prints the customer code after the dash, its API does not know it there."""
    return name.strip().upper().split("-")[0]


def _details(client: JlcClient, code: str) -> dict[str, Any] | None:
    """Record of one order with the links of its files, as the website sends it. ``None``: the page never showed it.

    Read from the page of the orders, whose search box loads the payment that holds the order.
    """
    def find(data: dict[str, Any]) -> dict[str, Any] | None:
        return next((o.get("myOrdersRecord") or {} for o in data.get("unionOrderInfoVOList") or [] if o.get("orderCode") == code), None)

    data = client.watch(ORDERS_PAGE, BATCH_ORDERS_PATH, lambda d: find(d) is not None, SEARCH % json.dumps(code))
    return find(data) if data else None


def _target(folder: Path, code: str, record: dict[str, Any], kind: str, suffix: str) -> Path:
    """Path of a saved file. Names come from the website: what could leave ``folder`` is replaced."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{code}_{kind}_{record.get('orderFileName') or ''}").strip("_.")
    return folder / (stem + suffix)


def _suffix(data: bytes, kind: str) -> str:
    """Extension from the first bytes, because the website may name a file without one."""
    if data.startswith(b"PK"):          # also the signature of an Excel file
        return ".zip" if kind == "gerber" else ".xlsx"
    if data.startswith(b"Rar!"):
        return ".rar"
    if data.lstrip()[:1] in (b"<", b"{"):
        # The website shows a page or a JSON message instead of an HTTP error.
        raise ValueError("the site sent a message instead of the file: log in again, or the file is no longer kept")
    return ".bin" if kind == "gerber" else ".csv"


def download_files(client: JlcClient, name: str, folder: Path) -> dict[str, Any]:
    """Save the files of the order ``name`` in ``folder``.

    ``name`` is the number printed by the website, ``Y1-1234567A`` or ``Y1``. A board gives its Gerber archive, an
    assembly its parts list and its placement file. An existing file is kept and reported as ``exists``.
    Raises ``LookupError`` when the account has no such order.
    """
    code = order_code(name)
    batch = next((b["batch"] for b in list_batches(client) if any(o["order"] == code for o in b["orders"])), None)
    if batch is None:
        raise LookupError(f"No order {code} in this account")
    record = _details(client, code)
    if record is None:
        raise LookupError(f"The page of the orders did not show {code}: open it in the browser and check that you are logged in")
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for field, kind in FILE_LINKS.items():
        if not record.get(field):
            continue
        # The extension is only known after the download, so any extension counts as already there.
        stem = _target(folder, code, record, kind, "").name
        known = next((p for p in folder.iterdir() if p.is_file() and p.stem == stem), None)
        if known:
            files.append({"kind": kind, "status": "exists", "file": str(known)})
            continue
        link = urlsplit(record[field])
        try:
            data = client.download(link.path, dict(parse_qsl(link.query)))
            target = _target(folder, code, record, kind, _suffix(data, kind))
            target.write_bytes(data)
            files.append({"kind": kind, "status": "downloaded", "file": str(target), "bytes": len(data)})
        except ValueError as exc:
            files.append({"kind": kind, "status": "failed", "error": str(exc)})
    return {"order": code, "batch": batch, "files": files}
