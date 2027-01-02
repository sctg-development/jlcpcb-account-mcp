# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Download component datasheets (PDF) referenced by the JLCPCB catalogue.

The catalogue row of a part carries two links (see ``catalog.to_part``): a signed link on
JLCPCB's own object storage (preferred, expires after a while) and a public lcsc.com link.
Downloads go straight from this process over HTTPS, never through the logged-in browser, and
only from the host allow-list below, so a tampered catalogue answer cannot make the server
fetch an arbitrary URL.
"""

from __future__ import annotations

import re
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Domains a datasheet may come from: the domain itself or any of its sub-domains (never a look-alike).
ALLOWED_DOMAINS = ("aliyuncs.com", "lcsc.com", "jlcpcb.com")
MAX_BYTES = 50 * 1024 * 1024
_UA = "Mozilla/5.0 (jlcpcb-account-mcp datasheet downloader)"


def is_allowed_url(url: str) -> bool:
    """True for an https URL whose host ends with an allowed suffix."""
    parsed = urlparse(url or "")
    host = parsed.hostname or ""
    return parsed.scheme == "https" and any(host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS)


def safe_filename(code: str, model: str | None) -> str:
    """``C474881_KF301-5.0-2P.pdf``: only letters, digits, dot, dash and underscore survive."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{code}_{model or ''}").strip("_.")
    return f"{stem}.pdf"


def candidate_urls(part: dict[str, Any]) -> list[str]:
    """Datasheet links of a part in download order, keeping allowed hosts only."""
    ds = part.get("datasheet") or {}
    return [u for u in (ds.get("file"), ds.get("lcsc"), ds.get("official")) if u and is_allowed_url(u)]


def fetch_pdf(url: str) -> bytes:
    """Download ``url`` and return the bytes; raise ``ValueError`` if it is not a PDF or too large."""
    request = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(request, timeout=60) as response:
        if not is_allowed_url(response.geturl()):  # a redirect must not leave the allow-list
            raise ValueError(f"redirected outside the allow-list: {response.geturl()}")
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("file larger than the 50 MiB limit")
    if not data.startswith(b"%PDF"):
        raise ValueError("the answer is not a PDF")
    return data


def download_datasheets(parts: list[dict[str, Any]], directory: Path) -> list[dict[str, Any]]:
    """Save the datasheet of every part in ``directory`` and report one result per part.

    An existing file is kept (``status: exists``) so a second run only fetches what is missing.
    """
    directory.mkdir(parents=True, exist_ok=True)
    results = []
    for part in parts:
        code = part["code"]
        target = directory / safe_filename(code, part.get("model"))
        if target.exists():
            results.append({"code": code, "status": "exists", "file": str(target)})
            continue
        errors = []
        for url in candidate_urls(part):
            try:
                target.write_bytes(fetch_pdf(url))
                results.append({"code": code, "status": "downloaded", "file": str(target), "source": urlparse(url).hostname})
                break
            except (OSError, ValueError) as exc:
                errors.append(f"{urlparse(url).hostname}: {exc}")
        else:
            results.append({"code": code, "status": "failed", "errors": errors or ["no datasheet link in the catalogue"]})
    return results
