# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Summary of the DFM result: levels, units, and the real number of places when the site shortens its list."""
import pytest

from jlcpcb_account_mcp import dfm


def rule(name, limits=None, kind="CGT_LINE_SEGMENT"):
    """One rule of the site. ``limits``: thousandths of an inch, error below the first and warning below the second.

    Without limits, ``kind`` decides between error and warning.
    """
    text = {"cn": "", "en": name}
    return {"name": name, "range": limits, "type": kind, "language": {"title": text, "details": text}}


def place(number, *shape):
    """One place measured for the rule ``number`` of its action, with its shape."""
    return {"cat_num": number, "meas_shape": list(shape)}


# Invented. The layer "top" holds four distances around the limits, in a list that the site cut from 250 places, then a
# remark without length, and a good distance for the last rule. "drill" and "Assembly" have no result at all.
RESULT = {"actions": [
    {"language": {"description": {"en": "Routing"}},
     "categories": [rule("spacing", [4.0, 6.0, 8.0]), rule("sharp", kind="CGT_WARNING_VALUE"),
                    rule("lost pin", kind="CGT_ERROR_VALUE"), rule("quiet", [4.0, 6.0, 8.0])],
     "results": [{"layer": "top", "truncate": [{"cat_num": 0, "orig_num": 250}],
                  "meas": [place(0, 0.0, 0.0, "L", 0.0, 7.0), place(0, 100.0, -200.0, "L", 103.0, -200.0),
                           place(0, 0.0, 0.0, "L", 5.0, 0.0), place(0, 0.0, 0.0, "L", 4.0, 0.0),
                           place(1, "R", 1.0, 2.0, 3.0, 4.0, 0), place(3, 0.0, 0.0, "L", 9.0, 0.0)]},
                 {"layer": "drill", "meas": None, "truncate": None},
                 {"layer": "bottom", "meas": [place(2, "CIRCLE", 1000.0, 0.0, 5.0)]}]},
    {"language": {"description": {"en": "Assembly"}}, "categories": [rule("collision")], "results": None}],
    "check": {"board_base_info": {"cu_layers": 4, "size": {"x": 2.0, "y": 1.0}, "drill_sum": {"holes": {"total": 7}}}}}


def test_levels_and_units():
    """The level follows the limits of the site, and the lengths come out in millimetres."""
    result = dfm.summarise(RESULT)
    spacing = next(r for r in result["remarks"] if r["rule"] == "spacing")
    # 3 mil is an error; 4 and 5 are warnings, a limit reached exactly included; 7 is good.
    assert (spacing["errors"], spacing["warnings"], spacing["worst_mm"]) == (1, 2, 0.076)
    assert spacing["found"] == 250 and spacing["limits_mm"] == [0.102, 0.152]
    assert spacing["examples"][0] == {"level": "error", "layer": "top", "at_mm": [2.54, -5.08], "length_mm": 0.076}


def test_a_rule_without_limits_follows_its_type():
    """Without limits, the type of the rule gives the level. A rule with good places only is clean."""
    remarks = {r["rule"]: r for r in dfm.summarise(RESULT)["remarks"]}
    assert remarks["sharp"]["warnings"] == 1 and remarks["lost pin"]["errors"] == 1
    assert dfm.summarise(RESULT)["clean"] == ["quiet", "collision"]


def test_board_and_totals():
    """The totals count everything: ``examples`` shortens the lists, not the numbers."""
    result = dfm.summarise(RESULT, examples=1)
    assert (result["errors"], result["warnings"]) == (2, 3)
    assert result["board"] == {"layers": 4, "holes": 7, "size_mm": [50.8, 25.4], "files": []}


def test_wrong_files_and_records_never_reach_the_site(tmp_path):
    """Refused before any exchange: there is no client here, so a call would fail with another error."""
    with pytest.raises(ValueError):
        dfm.check_gerber(None, tmp_path / "board.kicad_pcb")
    # The record goes in the address of the page: other characters than digits could add a parameter to it.
    with pytest.raises(ValueError):
        dfm.analyse(None, "1&evil=2")
