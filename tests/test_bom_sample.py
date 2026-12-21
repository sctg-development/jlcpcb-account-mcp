"""Parses the real KiCad BOM export kept in tests/sample.csv (a quoted CSV with 11 columns)."""
from pathlib import Path

from jlcpcb_account_mcp import bom

SAMPLE = Path(__file__).with_name("sample.csv")


def test_real_kicad_bom_is_parsed_by_lcsc_column():
    need = bom.parse_bom_csv(SAMPLE.read_text(encoding="utf-8"))
    assert len(need) == 34
    # The Qty column wins over counting designators; these two lines are known from the file.
    assert need["C9196"] == 2 and need["C49678"] == 17
