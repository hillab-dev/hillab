"""The units in the guide to writing tests are the ones the code takes (#235)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hillab.util.quantity import (
    BASE_UNITS,
    BINARY_PREFIXES,
    SI_PREFIXES,
    TIME_ALIASES,
    UNPREFIXED,
    parse_quantity,
    parse_unit,
)

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "writing-tests.md"
SECTION = GUIDE.read_text(encoding="utf-8").split("### Units\n")[1].split("\n### ")[0]
PREFIXES = SECTION.split("take a prefix:")[1]


def test_the_table_lists_every_unit():
    listed = dict(re.findall(r"^\| `([^`]+)` \| ([^|(]+?) (?:\(.*)?\|$", SECTION, re.M))
    want = {u: what for u, what in BASE_UNITS.items() if u}
    assert listed == want | {"min": "minute", "h": "hour"}
    assert set(TIME_ALIASES) == {"min", "h"}


def test_the_prefixes_are_right():
    without = set(re.findall(r"`([^`]+)`", SECTION.split("All but")[1].split("take a prefix:")[0]))
    assert without == (UNPREFIXED - {""}) | set(TIME_ALIASES)
    si, binary = PREFIXES.split("`B` and `bit` also take")
    assert set(re.findall(r"`([^`]+)`", si.split("as in")[0])) == set(SI_PREFIXES) - {""}
    assert set(re.findall(r"`([^`]+)`", binary.split("as in")[0])) == set(BINARY_PREFIXES)


@pytest.mark.parametrize("name", ["degC", "°C"])
def test_the_error_suggests_c_for_celsius(name: str):
    for parse in (lambda: parse_unit(name), lambda: parse_quantity(f"20{name}")):
        with pytest.raises(ValueError, match=r"unknown unit .*write 'C'"):
            parse()


def test_the_error_lists_the_units():
    with pytest.raises(ValueError, match="unknown unit 'furlong'") as e:
        parse_unit("furlong")
    for unit in [*filter(None, BASE_UNITS), *TIME_ALIASES]:
        assert unit in str(e.value)
