from jlcpcb_account_mcp import units


def test_parse_milliwatts():
    assert units.parse_quantity("62.5mW") == (0.0625, "W")


def test_ohm_variants_are_equal():
    assert units.matches("1k\u03a9", "1k\u2126")
    assert units.matches("1k\u2126", "1kohm")


def test_power_threshold_handles_float_rounding():
    assert units.matches("75mW", ">=0.075W")
    assert units.matches("100mW", ">=75mW")
    assert not units.matches("62.5mW", ">=75mW")


def test_tolerance_sign_is_ignored():
    assert units.matches("\u00b11%", "1%")


def test_unit_mismatch_and_missing_value_never_match():
    assert not units.matches("100mW", ">=75mV")
    assert not units.matches(None, ">=1mW")
    assert not units.matches("-", ">=1mW")


def test_text_filter_is_case_insensitive():
    assert units.matches("Thick Film Resistor", "thick film resistor")
