# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Manufacturing check (DFM) of a printed circuit board by jlcdfm.com, from its Gerber files.

The site has no address that returns the result. It prepares the board on its server, then the page itself measures it,
in the browser. So this module uploads the archive, opens the page in a tab of its own, presses the button as a person
would, reads the result from the memory of the page, and closes the tab.

Lengths of the site are in thousandths of an inch; everything returned here is in millimetres, in the axes of the
Gerber files. The site keeps at most about a hundred remarks for each rule and layer: ``found`` gives the real number.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

from .client import JlcClient, JlcError, Site

_API = "/api/overseas-dfm-service/"
UPLOAD_PATH = _API + "pcbDfm/uploadGerber"  # multipart, field "gerberFile"
STATUS_PATH = _API + "pcbDfm/getParseStatus"  # GET

JLCDFM = Site("https://jlcdfm.com/", get=frozenset({STATUS_PATH}), upload=frozenset({UPLOAD_PATH}))

ARCHIVES = (".zip", ".rar")
MAX_BYTES = 50 * 1024 * 1024
MIL = 0.0254
# State of the preparation by the server: 1 = running, 2 = ready.
_RUNNING, _READY = 1, 2

# The page is made with React, which hangs its data on each element of the page. From a row of the result table, go up
# until the component that holds the whole result. If the site changes, `check_gerber` says that it found nothing.
_READ = """(()=>{
  for (const row of document.querySelectorAll('tr')) {
    const key = Object.keys(row).find(k => /^__reactFiber|^__reactInternal/.test(k));
    for (let f = key && row[key]; f; f = f.return) {
      const cache = f.memoizedProps && f.memoizedProps.value && f.memoizedProps.value.sourceCache;
      if (cache && cache.dfm && cache.dfm.actions)
        return cache.dfm.actions.some(a => a.results) ? JSON.stringify(cache.dfm) : 'waiting';
    }
  }
  return 'loading';
})()"""
_PRESS = """(()=>{
  const all = [...document.querySelectorAll('*')].filter(
    e => e.children.length < 2 && e.offsetParent && (e.innerText || '').trim() === 'DFM check');
  if (!all.length) return false;
  all.pop().click();
  return true;
})()"""


def check_gerber(client: JlcClient, archive: Path, timeout: float = 300, examples: int = 5) -> dict[str, Any]:
    """Send Gerber and drill files to jlcdfm.com and return its remarks. The caller must have the user's consent.

    ``archive``: zip or rar of the files. ``timeout``: seconds for each of the two steps, server then page.
    See ``summarise`` for the result; ``url`` opens the same board in the browser, with the drawings.
    """
    if archive.suffix.lower() not in ARCHIVES:
        raise ValueError(f"{archive.name}: the site wants {' or '.join(ARCHIVES)}")
    if archive.stat().st_size > MAX_BYTES:
        raise ValueError(f"{archive.name}: the site refuses files of more than 50 MB")
    # From here the board is known to a third party: nothing below can take it back.
    record = client.upload(UPLOAD_PATH, "gerberFile", archive)
    end = time.monotonic() + timeout
    while (status := client.get(STATUS_PATH, {"dfmRecordKeyId": record})) != _READY:
        if status != _RUNNING:
            raise JlcError(f"{archive.name}: jlcdfm.com could not read the files (state {status})")
        if time.monotonic() > end:
            raise JlcError(f"{archive.name}: not prepared after {timeout:.0f} s")
        time.sleep(2)
    return {"file": archive.name, **analyse(client, str(record), timeout, examples)}


def analyse(client: JlcClient, record: str, timeout: float = 300, examples: int = 5) -> dict[str, Any]:
    """Run the check of a board that is already on the site. ``record``: its identifier, digits only."""
    if not record.isdigit():
        raise ValueError("record must be the number given by the site")
    page = f"viewer?pcbUploadFileId={record}"
    end = time.monotonic() + timeout
    # A tab of its own: the user may be reading another board in theirs.
    with client.new_tab(page) as tab:
        pressed, text = False, "loading"
        while text in ("loading", "waiting"):
            if time.monotonic() > end:
                raise JlcError("jlcdfm.com gave no result in time. Open the page yourself to see: " + client.site.origin + page)
            time.sleep(2)
            text = tab.evaluate(_READ, timeout)
            # The board is drawn first. Before that, the button does nothing.
            if text == "waiting" and not pressed:
                time.sleep(3)
                pressed = tab.evaluate(_PRESS, timeout)
    return {"record": record, "url": client.site.origin + page, **summarise(json.loads(text), examples)}


def _millimetres(shape: list[Any]) -> tuple[list[float], float | None]:
    """Place of a remark and, when it is a distance, its length. A distance is drawn as ``x, y, "L", x, y``."""
    # A shape mixes numbers with words ("L", "CIRCLE"...). Its first two numbers are taken as its place.
    # For Python, True is a number as well: it must not count as one here.
    numbers = [v for v in shape if isinstance(v, (int, float)) and not isinstance(v, bool)]
    place = [round(v * MIL, 3) for v in numbers[:2]]
    if len(shape) == 5 and shape[2] == "L":
        return place, math.dist(shape[:2], shape[3:]) * MIL
    return place, None


def _level(rule: dict[str, Any], length: float | None) -> str:
    """``error``, ``warning`` or ``ok``, with the limits of the site: below the first one, below the second one, above."""
    limits = rule.get("range")
    if limits and length is not None:
        # A small tolerance: a length equal to a limit must not become a remark by rounding.
        return "error" if length < limits[0] * MIL - 1e-6 else "warning" if length < limits[1] * MIL - 1e-6 else "ok"
    return "error" if "ERROR" in rule.get("type", "") else "warning"


def summarise(result: dict[str, Any], examples: int = 5) -> dict[str, Any]:
    """Shorten the result of the site, some hundred kilobytes, to what a designer must read.

    ``remarks``: the rules with an error or a warning, the worst ones first. Each has ``errors``, ``warnings``,
    ``found`` (all the places measured, before the site shortens its list), ``worst_mm`` against ``limits_mm``
    (error below the first, warning below the second), and ``examples`` of places. ``clean``: names of the other rules.
    """
    remarks, clean = [], []
    # The site groups rules by action (drill, copper, solder mask...). Its groups are kept only as a label, because a
    # designer wants the worst remark first, whatever its group.
    for action in result["actions"]:
        for number, rule in enumerate(action["categories"]):
            places, found = [], 0
            # An action without results has nothing to report: its rules end in ``clean``.
            for layer in action["results"] or []:
                here = [m for m in layer.get("meas") or [] if m["cat_num"] == number]
                # "truncate" exists only for the layers whose list was shortened; it holds the number before the cut.
                cut = {c["cat_num"]: c["orig_num"] for c in layer.get("truncate") or []}
                found += max(cut.get(number, 0), len(here))
                for m in here:
                    at, length = _millimetres(m["meas_shape"])
                    places.append({"level": _level(rule, length), "layer": layer["layer"], "at_mm": at,
                                   "length_mm": None if length is None else round(length, 3)})
            title = rule["language"]["title"].get("en") or rule["name"]
            count = {level: sum(p["level"] == level for p in places) for level in ("error", "warning")}
            if not any(count.values()):
                clean.append(title)
                continue
            order = {"error": 0, "warning": 1, "ok": 2}
            places.sort(key=lambda p: (order[p["level"]], p["length_mm"] or 0))
            # Only a distance has a length to compare with the limits. A rule that gives none has no worst value.
            lengths = [p["length_mm"] for p in places if p["length_mm"] is not None]
            remarks.append({
                "rule": rule["name"], "title": title, "why": rule["language"]["details"].get("en"),
                "group": action["language"]["description"].get("en"), "errors": count["error"], "warnings": count["warning"],
                "found": found, "worst_mm": min(lengths) if lengths else None,
                "limits_mm": [round(v * MIL, 3) for v in rule["range"][:2]] if rule.get("range") else None,
                "examples": [p for p in places if p["level"] != "ok"][:examples]})
    # One error comes before any number of warnings.
    remarks.sort(key=lambda r: (-r["errors"], -r["warnings"]))
    base = result.get("check", {}).get("board_base_info", {})
    holes, size = (base.get("drill_sum") or {}).get("holes") or {}, base.get("size") or {}
    return {"board": {"layers": base.get("cu_layers"), "holes": holes.get("total"),
                      # The size of the board is in inches, unlike the remarks, which are in thousandths of an inch.
                      "size_mm": [round(size[k] * 25.4, 2) for k in ("x", "y") if size.get(k)],
                      "files": [f["name"] for f in result.get("files") or []]},
            "errors": sum(r["errors"] for r in remarks), "warnings": sum(r["warnings"] for r in remarks),
            "remarks": remarks, "clean": clean}
