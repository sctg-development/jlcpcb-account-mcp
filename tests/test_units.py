# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""The catalogue gives its values as texts. Read wrongly, they would let a part that is too weak pass a filter."""
from jlcpcb_account_mcp import units


def test_parse_milliwatts():
    """The prefix counts: 62.5 mW is 0.0625 W."""
    assert units.parse_quantity("62.5mW") == (0.0625, "W")


def test_ohm_variants_are_equal():
    """Unicode has two ohm signs and people also write "ohm": all of them are the same unit."""
    assert units.matches("1k\u03a9", "1k\u2126")
    assert units.matches("1k\u2126", "1kohm")


def test_power_threshold_handles_float_rounding():
    """75 mW passes a limit of 0.075 W, although the two computed numbers can differ in their last digits."""
    assert units.matches("75mW", ">=0.075W")
    assert units.matches("100mW", ">=75mW")
    assert not units.matches("62.5mW", ">=75mW")


def test_tolerance_sign_is_ignored():
    """The catalogue writes "±1%" where a user writes "1%"."""
    assert units.matches("\u00b11%", "1%")


def test_unit_mismatch_and_missing_value_never_match():
    """Watts never answer a question about volts, and a part without the value is refused, not guessed."""
    assert not units.matches("100mW", ">=75mV")
    assert not units.matches(None, ">=1mW")
    assert not units.matches("-", ">=1mW")


def test_text_filter_is_case_insensitive():
    """What is not a number is compared as words."""
    assert units.matches("Thick Film Resistor", "thick film resistor")
