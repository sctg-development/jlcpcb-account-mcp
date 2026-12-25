"""What JLCPCB understood of a Gerber file, and its opinion on the board (DFM: design for manufacturing).

The website offers it behind a button of its Gerber viewer: the file is copied to JLCPCB's tool jlcdfm.com, analysed
there, and the result is drawn on the board. The same calls are made here and the result, one JSON file, is
summarised. It answers two questions before an order:

* Was the archive read as intended? Role, side and size of each layer, files that were ignored, holes, copper layers.
* What would the factory complain about? Each rule with its limits, its real count, and the worst places.

This is an automatic opinion, not an acceptance: an engineer of JLCPCB still looks at an order, and the
rules are cautious ones, often wider than what the factory can do.

Format of the result, and what is proven about it: docs/jlcpcb-internal-api.md, section 7.
"""

from __future__ import annotations

import io
import json
import math
import time
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from .client import PROJECT_FILES_PATH, JlcError
from .projects import ProjectError, _all_pages, _find

MIL = 0.0254  # the rules and the positions are in thousandths of an inch
INCH = 25.4  # but the description of the board is in inches

# Parse status of the website: anything else than these two means "still working".
DONE, FAILED = 2, 3
# Seconds allowed to each of the two steps (copy, analysis). A 95 x 95 mm board took 11 s and about 25 s.
MAX_WAIT = 120
POLL = 2.0
# Places given per rule. The full list can be saved: hundreds of them would drown the reader.
EXAMPLES = 3

# Names for the rules whose English title is missing or unclear at JLCPCB (its own page shows an empty cell).
TITLES = {"line2poly": "Trace to copper area spacing", "line2line_same": "Trace spacing, same net", "pad2line": "Pad to trace spacing",
          "pad2poly": "Pad to copper area spacing", "tht2smd": "Through-hole pad to SMD pad spacing"}
# What the factory needs to make any board: (type, side) in the result, words for the user.
REQUIRED = {("SIGNAL", "TOP"): "top copper", ("SIGNAL", "BOTTOM"): "bottom copper", ("SOLDERMASK", "TOP"): "top solder mask",
            ("SOLDERMASK", "BOTTOM"): "bottom solder mask", ("ROUT", None): "board outline", ("DRILL", None): "drill file"}


# Files that describe the others and hold no drawing: JLCPCB is right to leave them out.
NOT_A_LAYER = (".gbrjob",)


# ---- Reading the result (no network) ---------------------------------------------------------------


def _mm(value: Any, unit: float) -> float | None:
    """Convert to millimetres; ``None`` stays ``None``, because JLCPCB leaves out what does not apply."""
    return None if value is None else round(value * unit, 3)


def _measure(shape: list[Any]) -> float | None:
    """Length in mils of a measured segment ``[x1, y1, "L", x2, y2]``; ``None`` for a mark (circle, rectangle)."""
    if len(shape) == 5 and shape[2] == "L":
        return math.hypot(shape[3] - shape[0], shape[4] - shape[1])
    return None


def _position(shape: list[Any]) -> dict[str, float] | None:
    """First point of a shape, in mm and in the coordinates of the Gerber file (y goes up, unlike in KiCad)."""
    numbers = [v for v in shape if isinstance(v, (int, float))]
    return {"x_mm": _mm(numbers[0], MIL), "y_mm": _mm(numbers[1], MIL)} if len(numbers) >= 2 else None


def _level(rule: dict[str, Any], value: float | None) -> str:
    """Colour given by JLCPCB: ``error`` (red), ``warning`` (orange) or ``notice`` (third column).

    A rule with limits ``[a, b, c]`` is red below ``a`` and orange below ``b``. A few rules have decreasing limits: there
    a large value is the bad one. A rule without limits is a mere detection, whose colour is in its type.
    """
    limits = rule.get("range")
    if not limits:
        return "error" if "ERROR" in (rule.get("type") or "") else "warning"
    if value is None:
        return "notice"
    sign = 1 if limits[0] <= limits[-1] else -1
    # A hair of tolerance: 6 mil read back from rounded coordinates may be 5.9998.
    if sign * value < sign * limits[0] - 1e-3:
        return "error"
    return "warning" if sign * value < sign * limits[1] - 1e-3 else "notice"


def findings(result: dict[str, Any]) -> list[dict[str, Any]]:
    """The rules with at least one remark, the most serious first.

    JLCPCB lists at most 50 places per rule and per layer, the worst first, and its page counts only those. ``total``
    is the real number. ``levels_complete`` is false when places left out may also be errors or warnings.
    """
    found = []
    for action in result.get("actions") or []:
        rules = action.get("categories") or []
        per_rule: dict[int, dict[str, Any]] = {}
        for layer in action.get("results") or []:
            hidden = {t["cat_num"]: t["orig_num"] for t in layer.get("truncate") or []}
            listed: dict[int, list[dict[str, Any]]] = {}
            for place in layer.get("meas") or []:
                listed.setdefault(place["cat_num"], []).append(place)
            for number, places in listed.items():
                rule = rules[number]
                rated = [(_level(rule, _measure(p["meas_shape"])), _measure(p["meas_shape"]), p) for p in places]
                entry = per_rule.setdefault(number, {"levels": Counter(), "total": 0, "layers": {}, "places": [], "complete": True})
                total = max(hidden.get(number, 0), len(places))
                entry["levels"].update(level for level, _, _ in rated)
                entry["total"] += total
                entry["layers"][layer["layer"]] = total
                # The list is sorted: once a mere notice is reached, nothing worse can follow.
                entry["complete"] &= total == len(places) or rated[-1][0] == "notice"
                entry["places"] += [{"layer": layer["layer"], "level": level, "value_mm": _mm(value, MIL),
                                     **(_position(p["meas_shape"]) or {})} for level, value, p in rated]
        for number, entry in per_rule.items():
            rule = rules[number]
            words = (rule.get("language") or {})
            order = {"error": 0, "warning": 1, "notice": 2}
            places = sorted(entry["places"], key=lambda p: order[p["level"]])  # stable: the worst value stays first
            found.append({
                "rule": rule["name"], "title": TITLES.get(rule["name"]) or (words.get("title") or {}).get("en") or rule["name"],
                "group": ((action.get("language") or {}).get("description") or {}).get("en") or action.get("name"),
                "why": (words.get("details") or {}).get("en") or "",
                "limits_mm": [_mm(v, MIL) for v in rule["range"]] if rule.get("range") and "LINE" in (rule.get("type") or "") else None,
                **{level + "s": entry["levels"][level] for level in ("error", "warning", "notice")},
                "total": entry["total"], "levels_complete": entry["complete"], "layers": entry["layers"], "places": places})
    return sorted(found, key=lambda f: (-bool(f["errors"]), -bool(f["warnings"]), f["group"], f["rule"]))


def layers(result: dict[str, Any], archive_names: list[str]) -> dict[str, Any]:
    """How each file of the archive was understood, with ``problems`` in words when something looks wrong.

    ``archive_names``: files of the archive JLCPCB received. A file it does not mention was ignored, which is
    the failure this check is for: the board would be made without it, and nobody would be told.
    """
    read, seen = [], set()
    for file in result.get("files") or []:
        box = file.get("boundbox")
        seen.add(file["file"].casefold())
        kind = "DRILL" if file.get("holes") is not None or "DRILL" in str(file.get("type")).upper() else file.get("type")
        read.append({"file": file["file"], "type": kind, "side": file.get("side"), "empty": not box,
                     "size_mm": [_mm(box["right"] - box["left"], INCH), _mm(box["top"] - box["bottom"], INCH)] if box else None})
    ignored = [n for n in archive_names if Path(n).name.casefold() not in seen and n.casefold() not in seen]
    problems = []
    for (kind, side), words in REQUIRED.items():
        found = [r for r in read if r["type"] == kind and side in (None, r["side"])]
        if not found:
            problems.append(f"{words}: not recognised in the archive")
        elif all(r["empty"] for r in found):
            problems.append(f"{words}: recognised, but the file is empty")
    copper = sum(r["type"] == "SIGNAL" for r in read)
    announced = ((result.get("check") or {}).get("board_base_info") or {}).get("cu_layers")
    if announced is not None and announced != copper:
        problems.append(f"{copper} copper files read, but JLCPCB counts {announced} copper layers")
    problems += [f"{n}: file ignored by JLCPCB" for n in ignored if not n.casefold().endswith(NOT_A_LAYER)]
    return {"recognised": read, "ignored": ignored, "problems": problems}


def board(result: dict[str, Any]) -> dict[str, Any]:
    """The board as measured by JLCPCB. Compare it with the design: a wrong size means a wrong unit or outline.

    Thickness and colours are left out on purpose: a Gerber file does not hold them, JLCPCB only assumes them.
    """
    info = (result.get("check") or {}).get("board_base_info") or {}
    size, drill = info.get("size") or {}, info.get("drill_sum") or {}
    holes, slots = drill.get("holes") or {}, drill.get("slots") or {}
    pads = (info.get("smt") or {}).get("smd_pads") or {}
    return {"size_mm": [_mm(size.get("x"), INCH), _mm(size.get("y"), INCH)], "copper_layers": info.get("cu_layers"),
            "min_trace_mm": _mm(info.get("min_line_width"), INCH), "min_spacing_mm": _mm(info.get("min_line_spacing"), INCH),
            "min_annular_ring_mm": _mm(holes.get("min_ring"), INCH),
            "holes": [{"diameter_mm": _mm(h.get("dia"), INCH), "count": h.get("count"), "plated": not h.get("npth")}
                      for h in holes.get("list") or []],
            "slots": [{"width_mm": _mm(s.get("width"), INCH), "length_mm": _mm(s.get("length"), INCH), "count": s.get("count"),
                       "plated": not s.get("npth")} for s in slots.get("list") or []],
            "smd_pads": {"top": pads.get("top"), "bottom": pads.get("bottom")}}


# ---- Asking JLCPCB ---------------------------------------------------------------------------------


def plan(client: Any, project_id: str, gerber_file_id: str = "") -> dict[str, Any]:
    """Choose the Gerber file to analyse. Without ``gerber_file_id`` the project must hold exactly one."""
    project = _find(client, project_id)
    rows = _all_pages(client, PROJECT_FILES_PATH, {"pageSize": 10, "projectBizKey": project_id, "fileName": "",
                                                   "bizFileType": "GERBER", "sortField": "createTime", "descFlag": True})
    chosen = [r for r in rows if gerber_file_id in ("", r["projectFileBizKey"])]
    if len(chosen) != 1:
        raise ProjectError("No such Gerber file in this project." if not chosen else
                           "Several Gerber files: give gerber_file_id (see project_details).")
    if not chosen[0].get("fileAccessId"):
        raise ProjectError("JLCPCB gives no access to this file yet; try again in a minute.")
    return {"project": {"id": project_id, "name": project.get("projectName")},
            "gerber": {"id": gerber_file_id or chosen[0]["projectFileBizKey"], "name": chosen[0].get("fileName")},
            "file_access_id": str(chosen[0]["fileAccessId"])}


def _wait(status: Any, seconds: float) -> bool:
    """Poll ``status()`` until the work is done. False when the time is over; raises when JLCPCB gave up."""
    end = time.monotonic() + seconds
    while True:
        value = status()
        if value == DONE:
            return True
        if value == FAILED:
            raise JlcError("JLCPCB could not read this file: check that the archive holds Gerber files.")
        if time.monotonic() >= end:
            return False
        time.sleep(POLL)


def _pending(record_id: str) -> dict[str, Any]:
    """Answer when JLCPCB needs more time: the caller comes back with the number instead of making another copy."""
    return {"status": "pending", "record_id": record_id, "note": "JLCPCB is still working. Call again with this record_id."}


def analyse(client: Any, chosen: dict[str, Any], save_to: Path | None = None) -> dict[str, Any]:
    """Copy the chosen file to jlcdfm.com, then ``read`` its analysis. The user must have agreed first."""
    record_id = client.dfm_copy(chosen["file_access_id"])
    if not _wait(lambda: client.dfm_copy_status(record_id), MAX_WAIT):
        return _pending(record_id)
    return read(client, record_id, save_to)


def read(client: Any, record_id: str, save_to: Path | None = None) -> dict[str, Any]:
    """Report of a file already copied to jlcdfm.com. Its analysis is started when it was not done yet.

    ``save_to``: existing folder that receives the pictures of both sides, as JLCPCB would make them, and the
    list of all the places. The names hold ``record_id``, so no file of the user is replaced.
    """
    with client.dfm_site() as site:
        files, result = _result(site, record_id)
        if result is None:
            site.start(record_id)

            def status() -> int:
                """The site says "finished" a moment before it replaces the old result: only the content proves it."""
                nonlocal files, result
                value = site.status(record_id)
                if value == DONE:
                    files, result = _result(site, record_id)
                return 1 if value == DONE and result is None else value

            if not _wait(status, MAX_WAIT):
                return _pending(record_id)
        # "dfmGenber" is spelled this way by JLCPCB: it is the archive as it was received.
        names = _archive_names(site.download(files["dfmGenber"])) if "dfmGenber" in files else None
        pictures = {side: site.download(files[kind]) for side, kind in (("top", "dfmPcbTop"), ("bottom", "dfmPcbBottom"))
                    if save_to and kind in files}
    remarks = findings(result)
    report = {"status": "done", "record_id": record_id, "layers": layers(result, names or []), "board": board(result),
              "findings": [{**f, "places": f["places"][:EXAMPLES]} for f in remarks if f["errors"] or f["warnings"]],
              "rules_run": [a["name"] for a in result["actions"] if a.get("last_time")],
              "notices": {f["title"]: f["total"] for f in remarks if not (f["errors"] or f["warnings"])}}
    if names is None:
        report["layers"]["problems"].append("The list of the files received (zip) is not available: ignored files cannot be found")
    if save_to:
        report["saved"] = _save(save_to, record_id, pictures, remarks)
    return report


def _result(site: Any, record_id: str) -> tuple[dict[str, str], dict[str, Any] | None]:
    """Files of the record by type, and the result, or ``None`` as long as the rules were not run.

    The copy alone already creates a result: it describes the layers and the board, but its lists of remarks are empty.
    Taken for the final one, it would tell the user that a faulty board is perfect. The date of each group of rules
    makes the difference: it is 0 until the group has been run.
    """
    files = {f["fileType"]: str(f["fileAccessId"]) for f in site.files(record_id)}
    if "dfmPcbParseJson" not in files:
        return files, None
    result = _unzip_json(site.download(files["dfmPcbParseJson"]))
    return files, result if any(a.get("last_time") for a in result.get("actions") or []) else None


def _unzip_json(data: bytes) -> dict[str, Any]:
    """The result is a JSON file in an archive, although its name ends with .json."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return json.loads(archive.read(archive.namelist()[0]))
    except (zipfile.BadZipFile, IndexError, ValueError) as exc:
        raise JlcError("The result of JLCPCB has an unexpected format; its website has probably changed.") from exc


def _archive_names(data: bytes) -> list[str] | None:
    """Files of the archive sent by the user. ``None`` for a .rar, which Python cannot list."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return [i.filename for i in archive.infolist() if not i.is_dir()]
    except zipfile.BadZipFile:
        return None


def _save(folder: Path, record_id: str, pictures: dict[str, bytes], remarks: list[dict[str, Any]]) -> list[str]:
    """Write the pictures and the full list of places; return the paths."""
    content = {f"dfm-{record_id}-{side}.png": data for side, data in pictures.items()}
    content[f"dfm-{record_id}.json"] = json.dumps(remarks, indent=1, ensure_ascii=False).encode("utf-8")
    for name, data in content.items():
        (folder / name).write_bytes(data)
    return [str(folder / name) for name in content]
