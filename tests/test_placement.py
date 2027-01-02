# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Check of the angles: an invented board with one chip, one LED, one connector and one resistor."""
import pytest

from jlcpcb_account_mcp import placement as p


def footprint(ref, at, pads):
    """Text of one part of a KiCad board. ``pads``: number, x, y, width, height, hole."""
    lines = [f'(footprint "x" (layer "F.Cu") (at {at}) (property "Reference" "{ref}" (at 0 0))']
    for number, x, y, w, h, hole in pads:
        turn = at.split()[2] if len(at.split()) > 2 else "0"
        lines.append(f'(pad "{number}" {"thru_hole" if hole else "smd"} rect (at {x} {y} {turn}) (size {w} {h})'
                     + (f" (drill {hole})" if hole else "") + ")")
    return " ".join(lines) + ")"


# Three leads on the left, two on the right: only one angle fits.
CHIP = [(1, -1, -1, 1, .6, 0), (2, -1, 0, 1, .6, 0), (3, -1, 1, 1, .6, 0), (4, 1, 1, 1, .6, 0), (5, 1, -1, 1, .6, 0)]
TWO = [(1, -1, 0, .8, .8, 0), (2, 1, 0, .8, .8, 0)]
HOLES = [(1, -2, 0, 1.6, 1.6, 1), (2, 2, 0, 1.6, 1.6, 1), ("SH", 0, 3, 3, 3, 2)]
BOARD = "(kicad_pcb (version 1) (setup (aux_axis_origin 100 50)) " + " ".join([
    footprint("U1", "110 60 90", CHIP), footprint("D1", "120 60", TWO), footprint("R1", "125 60", TWO), footprint("J1", "130 60", HOLES)]) + ")"


def drawn(pads, title="part", polar=True, turn=0):
    """The same part as the catalogue would draw it, turned by ``turn``."""
    return {"title": title, "polar": polar, "pads": [[str(n), *(round(v, 6) for v in p._turn(x, y, turn)), hole, min(w, h) / 2]
                                                     for n, x, y, w, h, hole in pads]}


# A chip and an LED have a direction, a resistor has none, and the holes of a connector must fit as well.
BOM = "Comment,Designator,LCSC Part #\nchip,U1,C1001\nled,D1,C1002\nres,R1,C1003\nusb,J1,C1004\n"


def cpl(angles, header="Designator,Mid X,Mid Y,Layer,Rotation"):
    """Placement file of the board, at 0 degrees except in ``angles``. This file counts Y upwards."""
    places = {"U1": (110, 60), "D1": (120, 60), "R1": (125, 60), "J1": (130, 60)}
    return header + "\n" + "\n".join(f"{r},{x}mm,{-y}mm,Top,{angles.get(r, 0)}" for r, (x, y) in places.items())


def parts(**changes):
    """Drawings of the catalogue for the four parts. ``changes``: another one for a code, None when there is none."""
    return {"C1001": drawn(CHIP), "C1002": drawn(TWO), "C1003": drawn(TWO, "R0603", polar=False), "C1004": drawn(HOLES), **changes}


def test_right_angles_are_clean():
    """Starting point of the other tests: a file that matches the board has nothing to correct."""
    result = p.check(BOARD, BOM, cpl({"U1": 90}), parts())
    assert result["clean"] and result["ok"] == ["D1", "J1", "R1", "U1"] and result["corrections"] == {}


def test_a_chip_drawn_with_another_zero_gets_its_correction():
    """The zero of the catalogue is a quarter of a turn away: the right angle is given, and what to add to the file."""
    result = p.check(BOARD, BOM, cpl({"U1": 90}), parts(C1001=drawn(CHIP, turn=90)))
    assert result["turn"][0]["ref"] == "U1" and result["turn"][0]["use_angle"] == 0
    # From 90 to 0 degrees is 270 to add: a correction is never negative.
    assert result["corrections"] == {"C1001": 270} and not result["clean"]


def test_the_correction_makes_the_file_right():
    """The correction of the first check, added to the file, must leave nothing to say at the second one."""
    wrong = parts(C1001=drawn(CHIP, turn=180))
    added = p.check(BOARD, BOM, cpl({"U1": 90}), wrong)["corrections"]["C1001"]
    assert p.check(BOARD, BOM, cpl({"U1": (90 + added) % 360}), wrong)["clean"]


def test_two_leads_with_a_direction_need_a_person_but_a_resistor_does_not():
    """An LED turned round still falls on its pads, and only a person can settle it. A resistor works both ways."""
    result = p.check(BOARD, BOM, cpl({"U1": 90, "D1": 180, "R1": 180}), parts())
    assert [x["ref"] for x in result["look"]] == ["D1"] and "R1" in result["ok"]
    # A doubt is not a correction: applied without a look, it could turn a good LED.
    assert "C1002" not in result["corrections"]


def test_numbers_that_never_agree_need_a_person():
    """The leads fall on pads, but never on those with their numbers: the tool must not choose between two drawings."""
    swapped = [(5 - n if n < 5 else 5, *rest) for n, *rest in CHIP]
    result = p.check(BOARD, BOM, cpl({"U1": 90}), parts(C1001=drawn(swapped)))
    assert "disagree" in result["look"][0]["why"]


def test_the_shape_gives_the_angle_when_the_numbers_are_mirrored():
    """Three legs fit in one way only, so the angle is known. What each leg does is still to be checked."""
    three = [(1, -1, -1, 1, .6, 0), (2, -1, 1, 1, .6, 0), (3, 1, 0, 1, .6, 0)]
    mirrored = [({1: 2, 2: 1, 3: 3}[n], *rest) for n, *rest in three]
    board = "(kicad_pcb (version 1) " + footprint("Q1", "50 60", three) + ")"
    result = p.check(board, "Designator,LCSC Part #\nQ1,C1009\n", "Designator,Mid X,Mid Y,Layer,Rotation\nQ1,50,-60,Top,0\n",
                     {"C1009": drawn(mirrored, turn=180)})
    assert result["look"][0]["use_angle"] == 180 and "disagree" in result["look"][0]["why"]


def test_the_tab_of_a_free_shape_counts_as_pad():
    """The size in the file is the one of a small anchor: without the polygon, a lead on the tab would seem to miss."""
    text = ('(kicad_pcb (footprint "x" (at 0 0) (property "Reference" "Q1") (pad "2" smd custom (at 0 0) (size 1 1) '
            '(primitives (gr_poly (pts (xy 0 -1) (xy 4 -1) (xy 4 1) (xy 0 1)))))))')
    assert p.board_pads(text)["Q1"][0].holds(3.5, 0.5)


def test_another_footprint_is_a_misfit():
    """Three times larger, the leads miss the pads at every angle: wrong part or wrong footprint."""
    wide = [(n, x * 3, y * 3, w, h, hole) for n, x, y, w, h, hole in CHIP]
    assert p.check(BOARD, BOM, cpl({"U1": 90}), parts(C1001=drawn(wide)))["misfit"][0]["ref"] == "U1"


def test_a_part_counted_from_its_lead_1_must_move():
    """The zero of a part can be its lead 1 or its middle: the machine would then put it 5 mm away."""
    # The three contacts of a terminal, counted from the first one by KiCad and from the middle by the catalogue.
    row = [(i + 1, i * 5, 0, 2, 2, 1) for i in range(3)]
    middle = [(n, x - 5, y, w, h, hole) for n, x, y, w, h, hole in row]
    # The move on the board turns with the part. `moves` is given for 0 degrees, so it is the same for all of them.
    for angle, move in ((0, [5, 0]), (90, [0, 5]), (180, [-5, 0])):
        board = "(kicad_pcb (version 1) " + footprint("J9", f"50 60 {angle}", row) + ")"
        text = f"Designator,Mid X,Mid Y,Layer,Rotation\nJ9,50mm,-60mm,Top,{angle}\n"
        result = p.check(board, "Designator,LCSC Part #\nJ9,C1009\n", text, {"C1009": drawn(middle)})
        assert result["move"][0]["move_mm"] == move and result["moves"] == {"C1009": [5, 0]} and not result["clean"]
        # The corrected file is right, and with a part drawn the other way round the angle is given as well.
        again = text.replace("50mm,-60mm", f"{50 + move[0]}mm,{-60 + move[1]}mm")
        assert p.check(board, "Designator,LCSC Part #\nJ9,C1009\n", again, {"C1009": drawn(middle)})["clean"]
        turned = p.check(board, "Designator,LCSC Part #\nJ9,C1009\n", text, {"C1009": drawn(middle, turn=180)})
        assert turned["corrections"] == {"C1009": 180} and turned["moves"] == {"C1009": [5, 0]}


def test_pads_that_only_overlap_are_reported():
    """The leads touch the pads without being centred on them: the joint may be weak, so a person looks."""
    longer = [(n, x * 1.7, y, w, h, hole) for n, x, y, w, h, hole in TWO]
    assert p.check(BOARD, BOM, cpl({"U1": 90}), parts(C1002=drawn(longer)))["look"][0]["partly"]


def test_holes_at_other_distances_are_reported():
    """One hole is 0.31 mm away, over the limit of 0.25: a rigid part may refuse to enter."""
    moved = [(n, x, y + (0.31 if n == "SH" else 0), w, h, hole) for n, x, y, w, h, hole in HOLES]
    found = p.check(BOARD, BOM, cpl({"U1": 90}), parts(C1004=drawn(moved)))["look"][0]
    assert found["ref"] == "J1" and found["hole_mismatch_mm"] == 0.31


def test_shield_and_joined_contacts_are_not_mistaken_for_numbers():
    """P1 is the pad 1, and A1B12 is A1. A shield is not the pad 1: it would vote for a wrong angle."""
    pads = {"1": ["one"], "A1": ["a1"], "SH": ["shield"]}
    assert p._same("P1", pads) == ["one"] and p._same("A1B12", pads) == ["a1"]
    assert p._same("SHIELD1", pads) == []


def test_lower_side_turns_as_the_site_shows_it():
    """A part under the board is seen through it, so left and right change places."""
    # Read on the preview of jlcpcb.com, 2026-12-31: a SOT-23-5 below, angle 0 then 90, seen from below: the first lead was
    # at the lower left, then at the lower right. From above, left and right change places.
    part = {"title": "SOT", "polar": True, "pads": [["1", -0.95, 1.15, 0, 0.2]]}
    for angle, x in ((0, 0.95), (90, -1.15)):
        y = 1.15 if angle == 0 else 0.95
        assert p.compare(part, [p.Pad("1", x, y, 0.3, 0.3)], p.Place(0, 0, angle, True))["verdict"] == "ok"


def test_origin_of_the_board_and_headers_of_kicad():
    """KiCad can count from the drill origin, with headers of its own: its file is read as it is."""
    text = "Ref,Val,Package,PosX,PosY,Rot,Side\nU1,chip,x,10.0,-10.0,90.0,top\n"
    assert p.check(BOARD, "Reference;LCSC\nU1;C1001\n", text, parts())["ok"] == ["U1"]


def test_missing_things_are_never_clean():
    """What could not be compared is named and is not clean: silence would be read as "all is right"."""
    result = p.check(BOARD, BOM + "x,U9,C1001\n", cpl({"U1": 90}), parts(C1004=None))
    assert result["not_drawn"] == [{"ref": "J1", "code": "C1004"}] and result["without_place"] == ["U9"] and not result["clean"]


def test_drawing_of_the_catalogue():
    """Units of ten mils become millimetres around the origin of the drawing. Shapes other than pads are ignored."""
    line = "PAD~RECT~4010~2990~10~4~11~~1~2~points~0~id"
    part = p.catalogue_part({"title": "C0603", "dataStr": {"head": {"x": 4000, "y": "3000"}, "shape": [line, "TRACK~1"]},
                             "customData": {"jlcPara": {"polarity": "1"}}})
    # The catalogue gives a direction to some ceramic capacitors: the name of the package decides.
    assert part == {"title": "C0603", "polar": False, "pads": [["1", 2.54, -2.54, 1.016, 0.508]]}


def test_wrong_files():
    """A wrong file gives an error: an empty result would look like a board without fault."""
    for text in ("hello", "(kicad_sch (version 1))", "(kicad_pcb (a"):
        with pytest.raises(ValueError):
            p.board_pads(text)
    with pytest.raises(ValueError):
        p.read_placement("a,b\n1,2\n")
