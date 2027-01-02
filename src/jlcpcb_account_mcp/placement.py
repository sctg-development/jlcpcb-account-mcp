# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Check the placement file of an assembly: is each part turned as the catalogue draws it?

Why it exists: the angle zero of a part is not the same in KiCad and in the catalogue of JLCPCB. A placement file that
is right in KiCad can therefore ask for a chip turned by 90 degrees, and nobody sees it but the person who looks at the
preview, part by part. Here the pads of the catalogue are laid on the pads of the board, with the place and the angle of
the file. When each lead falls on the pad with its own number, the angle is right.

The calculation needs three things: the KiCad board (position and number of its pads), the two files of the assembly,
and the pads of the catalogue, which `quote.py` reads while the site shows its preview.

Axes: millimetres, X to the right, Y DOWN, as in KiCad and in the drawings of the catalogue. The placement file has Y up.
Angles: degrees, counter-clockwise seen from above.
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass
from typing import Any

# Unit of the drawings of the catalogue: ten mils, a hundredth of an inch.
UNIT = 0.254
# A lead may touch the edge of its pad. More than rounding, less than any real fault.
MARGIN = 0.05
# Holes are not forgiving: from this difference between two distances, a rigid part may refuse to enter.
HOLE_LIMIT = 0.25
TURNS = (0, 90, 180, 270)


@dataclass(frozen=True)
class Pad:
    """One pad. ``angle`` turns the rectangle ``width`` x ``height``; ``hole`` is 0 for a surface pad."""

    number: str
    x: float
    y: float
    width: float
    height: float
    angle: float = 0.0
    hole: float = 0.0

    def holds(self, x: float, y: float, reach: float = MARGIN) -> bool:
        """Is this point on the pad, or nearer than ``reach`` to its edge? A round pad counts as its square."""
        dx, dy = _turn(x - self.x, y - self.y, -self.angle)
        return abs(dx) <= self.width / 2 + reach and abs(dy) <= self.height / 2 + reach


def _turn(x: float, y: float, degrees: float) -> tuple[float, float]:
    """Turn a point counter-clockwise on the screen. The signs are those of axes with Y down."""
    a = math.radians(degrees)
    return x * math.cos(a) + y * math.sin(a), -x * math.sin(a) + y * math.cos(a)


# --- the KiCad board --------------------------------------------------------------------------------------------------

_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([()])|([^\s()"]+)')


def _parse(text: str) -> list[Any]:
    """Read the nested lists of a KiCad file. No library: this format has only lists, words and quoted words."""
    stack: list[list[Any]] = [[]]
    for quoted, bracket, word in _TOKEN.findall(text):
        if bracket == "(":
            stack.append([])
        elif bracket == ")":
            if len(stack) < 2:
                raise ValueError("Not a KiCad file: too many closing brackets")
            closed = stack.pop()
            stack[-1].append(closed)
        else:
            stack[-1].append(word or quoted)
    if len(stack) != 1 or not stack[0] or not isinstance(stack[0][0], list):
        raise ValueError("Not a KiCad file, or a file that was cut")
    return stack[0][0]


def _child(node: list[Any], name: str) -> list[Any]:
    """Values of the first list called ``name`` inside ``node``; empty when there is none."""
    return next((item[1:] for item in node if isinstance(item, list) and item and item[0] == name), [])


def board_pads(text: str) -> dict[str, list[Pad]]:
    """Pads of each part of a ``.kicad_pcb`` file, by reference, where they are on the board.

    Pads without a number (mechanical holes, windows of paste) are left out: nothing can be compared with them.
    Reads the format of KiCad 6 and later. A part on the lower side is already mirrored in the file.
    """
    root = _parse(text)
    if not root or root[0] != "kicad_pcb":
        raise ValueError("This is not a KiCad board (.kicad_pcb)")
    found: dict[str, list[Pad]] = {}
    for part in (n for n in root if isinstance(n, list) and n and n[0] == "footprint"):
        # KiCad 8 and later: (property "Reference" "R1"). KiCad 6 and 7: (fp_text reference "R1").
        name = next((n[2] for n in part if isinstance(n, list) and len(n) > 2
                     and (n[:2] == ["property", "Reference"] or n[:2] == ["fp_text", "reference"])), None)
        at = [float(v) for v in _child(part, "at")]
        if name is None or len(at) < 2:
            continue
        turn = at[2] if len(at) > 2 else 0.0
        for pad in (n for n in part if isinstance(n, list) and n and n[0] == "pad" and n[1]):
            here = [float(v) for v in _child(pad, "at") if re.fullmatch(r"-?[\d.]+", v)]
            size = [float(v) for v in _child(pad, "size")]
            hole = next((float(v) for v in _child(pad, "drill") if isinstance(v, str) and re.fullmatch(r"[\d.]+", v)), 0.0)
            # A pad with a free shape (tab of a SOT-89) only gives the size of its anchor: take the box around its polygons.
            for shape in _child(pad, "primitives"):
                corners = [(float(v[1]), float(v[2])) for v in _child(shape, "pts") if isinstance(v, list) and v[0] == "xy"]
                if corners and shape[0] == "gr_poly":
                    size = [max(size[i], 2 * max(abs(c[i]) for c in corners)) for i in (0, 1)]
            dx, dy = _turn(here[0], here[1], turn)
            # The angle of a pad in the file already contains the angle of its part; its position does not.
            found.setdefault(name, []).append(
                Pad(pad[1], at[0] + dx, at[1] + dy, size[0], size[1], here[2] if len(here) > 2 else 0.0, hole))
    return found


def board_origin(text: str) -> tuple[float, float]:
    """Drill and place origin of the board, from which KiCad may count the placement file. (0, 0) when it is not set."""
    values = _child(_child_node(_parse(text), "setup"), "aux_axis_origin")
    return (float(values[0]), float(values[1])) if len(values) == 2 else (0.0, 0.0)


def _child_node(node: list[Any], name: str) -> list[Any]:
    """The first list called ``name`` itself, with its name; empty when there is none."""
    return next((item for item in node if isinstance(item, list) and item and item[0] == name), [])


# --- the two files of the assembly ------------------------------------------------------------------------------------

def _rows(text: str) -> tuple[list[str], list[dict[str, str]]]:
    """Lines of a CSV file, whatever its separator: KiCad, spreadsheets and other tools do not agree on it."""
    text = text.lstrip("\ufeff")
    first = text.splitlines()[0] if text.strip() else ""
    reader = csv.DictReader(io.StringIO(text), delimiter=max(",;\t", key=lambda d: (first.count(d), d == ",")))
    return list(reader.fieldnames or []), list(reader)


def _column(headers: list[str], pattern: str, what: str) -> str:
    """The header that matches ``pattern``, or an error with the headers of the file."""
    for header in headers:
        if re.search(pattern, header.strip(), re.I):
            return header
    raise ValueError(f"No column for {what} in {headers}")


def read_bom(text: str) -> dict[str, str]:
    """``{reference: LCSC code}`` of a parts list. Lines without a code are left out: the site does not solder them."""
    headers, rows = _rows(text)
    refs = _column(headers, r"designator|reference", "the references")
    codes = _column(headers, r"lcsc|jlc.*part|supplier part", "the LCSC codes")
    return {ref: row[codes].strip().upper() for row in rows if re.fullmatch(r"C\d{3,9}", (row[codes] or "").strip(), re.I)
            for ref in re.split(r"[,\s]+", row[refs] or "") if ref}


@dataclass(frozen=True)
class Place:
    """One line of the placement file, in the axes of the board (Y down)."""

    x: float
    y: float
    angle: float
    bottom: bool


def read_placement(text: str) -> dict[str, Place]:
    """``{reference: Place}`` of a placement file, from KiCad or already with the headers of JLCPCB."""
    headers, rows = _rows(text)
    ref = _column(headers, r"designator|^ref", "the references")
    x, y = _column(headers, r"mid ?x|pos ?x", "X"), _column(headers, r"mid ?y|pos ?y", "Y")
    angle, side = _column(headers, r"^rot", "the angle"), _column(headers, r"layer|side", "the side")
    number = lambda value: float(re.sub(r"\s*mm$", "", value.strip()))
    return {row[ref].strip(): Place(number(row[x]), -number(row[y]), float(row[angle]) % 360,
                                    row[side].strip().lower().startswith("b")) for row in rows if row[ref]}


# --- the catalogue ----------------------------------------------------------------------------------------------------

def catalogue_part(drawing: dict[str, Any]) -> dict[str, Any]:
    """Shorten a drawing of the catalogue to what the check needs, small enough for the cache.

    Returns ``title``, ``polar`` (False only when the catalogue says that the part has no direction) and ``pads``:
    ``[number, x, y, hole, half]`` in mm around the point that the machine holds; ``half`` is half of the short side.
    """
    data, pads = drawing["dataStr"], []
    x0, y0 = float(data["head"]["x"]), float(data["head"]["y"])
    for shape in data["shape"]:
        # A pad is one line of text: PAD~shape~x~y~width~height~layer~net~number~radius of the hole~...
        f = shape.split("~") if shape.startswith("PAD~") else []
        if len(f) > 9:
            pads.append([f[8], round((float(f[2]) - x0) * UNIT, 4), round((float(f[3]) - y0) * UNIT, 4),
                         round(float(f[9] or 0) * 2 * UNIT, 3), round(min(float(f[4]), float(f[5])) / 2 * UNIT, 3)])
    title = drawing.get("title") or ""
    told = ((drawing.get("customData") or {}).get("jlcPara") or {}).get("polarity")
    # The catalogue says that some ceramic capacitors have a direction. A plain chip (R0603, C1206...) never has one.
    return {"title": title, "polar": str(told) != "0" and not re.fullmatch(r"[RCLF]\d{4}", title), "pads": pads}


def _same(number: str, pads: dict[str, list[Pad]]) -> list[Pad]:
    """Pads of the board with this number. The catalogue writes ``P1`` for 1, or ``A1B12`` for two joined contacts."""
    # At most two letters: "SHIELD1" is not the contact 1. The plain match comes first, for a connector with both "A1" and "1".
    names = [number, re.sub(r"^[A-Za-z]{1,2}(?=\d+$)", "", number), *re.findall(r"(?<![A-Z])[A-Z]\d+", number)]
    return next((pads[n] for n in names if n in pads), [])


def compare(part: dict[str, Any], board: list[Pad], place: Place) -> dict[str, Any]:
    """Lay the catalogue part on the pads of the board, and say if its angle and its position are right.

    The verdicts are those of `_fit`, and one more, ``move``: the part fits, but away from the place of the file. KiCad puts the
    origin of most parts with wires on their lead 1, and the catalogue in the middle. ``move_mm`` is what to add to X and Y of the
    file, and ``own_move_mm`` the same for a part at 0 degrees on the upper side, which is the same for each part of a code.
    """
    found = _fit(part, board, place)
    if found["verdict"] != "misfit" or not part["pads"] or not board:
        return found
    for x, y in _shifts(part, board, place):
        moved = _fit(part, board, Place(place.x + x, place.y + y, place.angle, place.bottom))
        if moved["verdict"] != "misfit":
            own = _turn(-x if place.bottom else x, y, -place.angle)
            # The file counts Y upwards. "+ 0" turns "-0.0" into "0.0".
            return {**moved, "verdict": "move", "move_mm": [round(x, 2) + 0, round(-y, 2) + 0],
                    "own_move_mm": [round(own[0], 2) + 0, round(-own[1], 2) + 0]}
    return found


def _shifts(part: dict[str, Any], board: list[Pad], place: Place) -> list[tuple[float, float]]:
    """Moves worth a try: those that bring the leads on the pads with their numbers, then one that joins the two middles.

    The first ones are better: a row of three contacts also fits when it is moved by one contact, but then the numbers disagree.
    """
    by_number: dict[str, list[Pad]] = {}
    for pad in board:
        by_number.setdefault(pad.number, []).append(pad)
    by_names, by_middle = [], []
    middle = lambda values: (min(values) + max(values)) / 2
    for turn in TURNS:
        leads = [(_same(number, by_number), *_laid(x, y, place, turn)) for number, x, y, _, _ in part["pads"]]
        # Only numbers written once: with two pads "1", nothing says which one is meant.
        pairs = [(pads[0].x - x, pads[0].y - y) for pads, x, y in leads if len(pads) == 1]
        # All the pairs must agree, or this angle is not the right one.
        if pairs and all(math.dist(pair, pairs[0]) < 2 * HOLE_LIMIT for pair in pairs):
            by_names.append((sum(x for x, _ in pairs) / len(pairs), sum(y for _, y in pairs) / len(pairs)))
        by_middle.append((middle([p.x for p in board]) - middle([x for _, x, _ in leads]),
                          middle([p.y for p in board]) - middle([y for _, _, y in leads])))
    return by_names + by_middle


def _laid(x: float, y: float, place: Place, turn: float) -> tuple[float, float]:
    """Where a point of the catalogue part falls on the board, when the part is turned by ``turn`` more than in the file."""
    x, y = _turn(x, y, place.angle + turn)
    # Under the board, the part is seen through it: left and right change places.
    return place.x + (-x if place.bottom else x), place.y + y


def _fit(part: dict[str, Any], board: list[Pad], place: Place) -> dict[str, Any]:
    """Lay the catalogue part on the pads of the board, at this place, and say if its angle is right.

    ``verdict``:

    * ``ok``: each lead is on the pad with its number;
    * ``turn``: it would be, with the angle ``use_angle``;
    * ``look``: the leads are on pads, but the numbers of the catalogue and of the board disagree at every angle, or the
      part has two leads and a direction. Catalogues do not agree on the first lead of a diode: a person must look;
    * ``misfit``: at no angle do the leads fall on the pads. Wrong part, wrong footprint, or wrong position: see `compare`.

    ``partly`` is added when the leads only touch the pads: the maker advises other pads, and the joint may be weak.
    ``hole_mismatch_mm`` is added when the holes of the two drawings are not at the same distances.
    """
    by_number: dict[str, list[Pad]] = {}
    for pad in board:
        by_number.setdefault(pad.number, []).append(pad)

    def leads(turn: float) -> list[tuple[str, float, float, float, float]]:
        """Leads of the part on the board: number, x, y, hole, half of the short side."""
        return [(number, *_laid(x, y, place, turn), hole, half) for number, x, y, hole, half in part["pads"]]

    # First the middle of each lead must be on a pad. If no angle does it, it is enough that the two pads overlap.
    for touch in (False, True):
        on_pads, on_numbers = {}, {}
        for turn in TURNS:
            here = [(_same(n, by_number), x, y, half if touch else MARGIN) for n, x, y, _, half in leads(turn)]
            on_pads[turn] = all(any(p.holds(x, y, reach) for p in board) for _, x, y, reach in here)
            # Leads that the board does not know by name, a shield for example, cannot vote.
            known = [lead for lead in here if lead[0]]
            on_numbers[turn] = bool(known) and on_pads[turn] and all(
                any(p.holds(x, y, reach) for p in pads) for pads, x, y, reach in known)
        if any(on_pads.values()):
            break

    right = next((t for t in TURNS if on_numbers[t]), None)
    result: dict[str, Any] = {"angle": place.angle}
    if not part["pads"] or not any(on_pads.values()):
        result["verdict"] = "misfit"
    elif right == 0 or (on_pads[0] and not part["polar"]):
        # A part without direction may be soldered either way round: its numbers do not matter.
        result["verdict"] = "ok"
    elif right is None:
        result.update(verdict="look", why="the numbers of the catalogue and of the board disagree at every angle")
        fits = [t for t in TURNS if on_pads[t]]
        if len(fits) == 1 and fits[0]:
            # The shape alone proves the angle, a transistor with three legs for example. Makers do number them in both directions
            # (BCX56, BSS84), so the function of each leg is still to be read in the data sheet.
            result["use_angle"] = (place.angle + fits[0]) % 360
    elif on_pads[0] and len(part["pads"]) == 2:
        result.update(verdict="look", why="two leads and a direction: the catalogue numbers them the other way round")
    else:
        result.update(verdict="turn", use_angle=(place.angle + right) % 360)
    if touch and result["verdict"] != "misfit":
        result["partly"] = True
    best = right if right is not None else next((t for t in TURNS if on_pads[t]), 0)
    mismatch = _holes(leads(best), board)
    if mismatch > HOLE_LIMIT:
        result["hole_mismatch_mm"] = round(mismatch, 2)
    return result


def _holes(leads: list[tuple[str, float, float, float, float]], board: list[Pad]) -> float:
    """Largest difference between the distances of the holes in the two drawings, in mm.

    Only differences count: a whole part that is moved a little enters its holes all the same.
    """
    holes, shifts = [p for p in board if p.hole], []
    for _, x, y, hole, _ in leads:
        if hole and holes:
            near = min(holes, key=lambda p: math.dist((p.x, p.y), (x, y)))
            shifts.append((near.x - x, near.y - y))
    if not shifts:
        return 0.0
    return max(max(s[axis] for s in shifts) - min(s[axis] for s in shifts) for axis in (0, 1))


def check(board: str, bom: str, placement: str, parts: dict[str, dict[str, Any] | None]) -> dict[str, Any]:
    """Check every part of an assembly. The three first arguments are the texts of the files.

    ``parts``: ``{LCSC code: catalogue_part(...)}``, ``None`` for a part that the catalogue does not draw.
    Returns ``clean`` (nothing to do), the parts of each verdict that is not ``ok``, ``corrections``
    (``{code: degrees to add}``, when all the parts of a code agree), ``moves`` (``{code: [mm, mm] to add for a part at 0
    degrees}``, same condition), and what could not be compared.
    """
    pads, codes, places = board_pads(board), read_bom(bom), read_placement(placement)
    origin = board_origin(board)
    x0, y0 = origin if _from_origin(places, pads, origin) else (0.0, 0.0)
    result: dict[str, Any] = {"ok": [], "turn": [], "move": [], "look": [], "misfit": [], "not_drawn": [], "not_on_board": []}
    added: dict[str, set[float]] = {}
    moved: dict[str, set[tuple[float, float]]] = {}
    for ref, place in sorted(places.items()):
        code = codes.get(ref)
        if code is None:
            continue  # placed but not bought: the site leaves it out as well
        if ref not in pads:
            result["not_on_board"].append(ref)
            continue
        if not parts.get(code):
            result["not_drawn"].append({"ref": ref, "code": code})
            continue
        place = Place(place.x + x0, place.y + y0, place.angle, place.bottom)
        found = compare(parts[code], pads[ref], place)
        verdict = found.pop("verdict")
        moved.setdefault(code, set()).add(tuple(found.get("own_move_mm", (0.0, 0.0))))
        added.setdefault(code, set()).add((found.get("use_angle", place.angle) - place.angle) % 360)
        if verdict == "ok" and not found.keys() & {"hole_mismatch_mm", "partly"}:
            result["ok"].append(ref)
        else:
            # A doubt about the holes or the pads is worth a look even when the angle is right.
            result["look" if verdict == "ok" else verdict].append({"ref": ref, "code": code, "part": parts[code]["title"], **found})
    result["corrections"] = {code: next(iter(turns)) for code, turns in added.items() if len(turns) == 1 and turns != {0.0}}
    result["moves"] = {code: list(next(iter(ways))) for code, ways in moved.items() if len(ways) == 1 and ways != {(0.0, 0.0)}}
    result["without_place"] = sorted(ref for ref in codes if ref not in places)
    result["clean"] = not any(result[k] for k in ("turn", "move", "look", "misfit", "not_drawn", "not_on_board", "without_place"))
    return result


def _from_origin(places: dict[str, Place], pads: dict[str, list[Pad]], origin: tuple[float, float]) -> bool:
    """Is the placement file counted from the drill origin of the board, and not from the corner of the sheet?

    KiCad offers both and the file does not say which. The right one puts the parts nearer to their pads.
    """
    def distance(x0: float, y0: float) -> float:
        """Sum of the distances between each part and the middle of its pads, with this origin."""
        return sum(math.dist((place.x + x0, place.y + y0), (sum(p.x for p in pads[ref]) / len(pads[ref]),
                                                             sum(p.y for p in pads[ref]) / len(pads[ref])))
                   for ref, place in places.items() if ref in pads)
    return distance(*origin) < distance(0.0, 0.0)
