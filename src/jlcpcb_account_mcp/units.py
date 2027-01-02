# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Parsing and comparison of electronic quantities such as ``62.5mW`` or ``1k\u03a9``.

JLCPCB returns component attributes as display strings. To answer questions like
"power >= 75 mW" we must turn those strings into numbers. The API offers no
usable server-side parametric filter on the list endpoint (see
docs/jlcpcb-internal-api.md), so this filtering is done client-side.
"""

from __future__ import annotations

import re

# SI prefixes seen in component attributes. Both micro signs (U+00B5, U+03BC) and
# the ASCII "u" are accepted because vendors mix them.
_PREFIX = {"p": 1e-12, "n": 1e-9, "\u00b5": 1e-6, "\u03bc": 1e-6, "u": 1e-6,
           "m": 1e-3, "": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}

# Two different Unicode characters are used for the ohm sign (U+03A9 and U+2126).
_OHM = ("\u03a9", "\u2126")

_QTY = re.compile(
    r"^\s*(?P<op><=|>=|<|>|=)?\s*\u00b1?\s*(?P<num>\d+(?:\.\d+)?)\s*"
    r"(?P<prefix>[pn\u00b5\u03bcumkKMG]?)\s*"
    r"(?P<unit>W|\u03a9|\u2126|ohm|F|H|V|A|Hz|%)?\s*$"
)


def _canonical_unit(unit: str | None) -> str | None:
    if unit is None:
        return None
    return "\u03a9" if unit in _OHM or unit.lower() == "ohm" else unit


def parse_quantity(text: str) -> tuple[float, str | None] | None:
    """Parse ``"62.5mW"`` into ``(0.0625, "W")``.

    Returns ``None`` when ``text`` is not a plain number with an optional SI
    prefix and unit (for example ``"-"`` or ``"Thick Film Resistor"``).
    A leading ``\u00b1`` (tolerances) is ignored.
    """
    cond = parse_condition(text)
    if cond is None or cond[0] != "=":
        return None
    return cond[1], cond[2]


def parse_condition(spec: str) -> tuple[str, float, str | None] | None:
    """Parse a filter such as ``">=75mW"`` into ``(op, value_in_base_unit, unit)``.

    The operator defaults to ``"="``. Returns ``None`` if ``spec`` is not numeric.
    """
    m = _QTY.match(spec or "")
    if not m:
        return None
    value = float(m["num"]) * _PREFIX[m["prefix"]]
    return (m["op"] or "="), value, _canonical_unit(m["unit"])


def matches(attribute_value: str | None, spec: str) -> bool:
    """Tell whether a JLCPCB attribute value satisfies a user filter.

    Numeric filters (``">=75mW"``, ``"1k\u03a9"``) compare values in base units and
    require identical units when both sides have one. Non-numeric filters fall
    back to a case-insensitive text comparison (``"Thick Film Resistor"``).
    A missing attribute never matches.
    """
    if attribute_value is None:
        return False
    cond = parse_condition(spec)
    if cond is None:
        return attribute_value.strip().lower() == spec.strip().lower()
    op, wanted, wanted_unit = cond
    got = parse_quantity(attribute_value)
    if got is None:
        return False
    value, unit = got
    if wanted_unit and unit and wanted_unit != unit:
        return False
    # Relative epsilon: 0.075 W must equal 75 mW despite float rounding.
    eps = 1e-9 * max(abs(wanted), 1e-12)
    return {
        "=": abs(value - wanted) <= eps,
        ">=": value >= wanted - eps,
        "<=": value <= wanted + eps,
        ">": value > wanted + eps,
        "<": value < wanted - eps,
    }[op]
