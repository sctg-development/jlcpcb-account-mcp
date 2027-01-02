# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Parses tests/sample.csv: an invented board, in the exact format of a KiCad BOM export (a quoted CSV with 11 columns).

The board does not exist. This repository is public: never put the BOM of a real product here.
"""
from pathlib import Path

from jlcpcb_account_mcp import bom

SAMPLE = Path(__file__).with_name("sample.csv")


def test_kicad_bom_is_parsed_by_lcsc_column():
    """Lines without a code, or with two codes in one cell, are left out: no single part can be chosen for them."""
    need = bom.parse_bom_csv(SAMPLE.read_text(encoding="utf-8"))
    assert need == {"C49678": 6, "C1710": 2, "C28323": 1, "C17414": 4, "C17477": 1, "C17673": 2}
