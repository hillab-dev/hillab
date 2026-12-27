"""docs/troubleshooting.md lists every failure code, under whose fault it is."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from hillab.testkit.diagnosers import CORE_CODES, STATION_CODES

ROOT = Path(__file__).resolve().parents[2]
PAGE = (ROOT / "docs" / "troubleshooting.md").read_text(encoding="utf-8")
SECTIONS = {
    "code": "Your code",
    "test": "The test, the plan or the setup",
    "station": "The lab",
    "info": "Notes that aren't failures",
}
# raised inside HIL Lab and recorded as another code, by STATION_CODES
RENAMED = {code for code, (shown, _) in STATION_CODES.items() if shown != code}


def listed(kind: str) -> set[str]:
    section = PAGE.split(f"\n## {SECTIONS[kind]}\n")[1].split("\n## ")[0]
    firsts = re.findall(r"^\| (`[^|]+) \|", section, re.M)
    return {code for cell in firsts for code in re.findall(r"`([a-z_]+)`", cell)}


def _strings(node: ast.expr | None) -> list[str]:
    """A literal's value, or both values of ``a if x else b``."""
    if isinstance(node, ast.IfExp):
        return _strings(node.body) + _strings(node.orelse)
    return [node.value] if isinstance(node, ast.Constant) and isinstance(node.value, str) else []


def recorded() -> set[tuple[str, str]]:
    """(code, kind) of every diagnosis the source writes with a literal code and kind."""
    found = {pair for pair in STATION_CODES.values()}
    for path in (ROOT / "src" / "hillab").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            args = {k.arg: k.value for k in node.keywords}
            if name == "DiagnosisRecord":
                kinds = _strings(args.get("kind"))
                found |= {(c, k) for c in _strings(args.get("code")) for k in kinds}
            elif name == "BootFailed" and node.args:
                found |= {(c, "station") for c in _strings(node.args[0])}
    return found


def test_the_scan_finds_codes():
    assert {("build_failed", "code"), ("hang_confirmed", "code"), ("kernel_panic", "station")} <= (
        recorded()
    )


@pytest.mark.parametrize("kind", SECTIONS)
def test_every_code_is_listed_under_its_kind(kind: str):
    missing = {c for c, k in recorded() if k == kind} - listed(kind)
    assert not missing, f"add to '{SECTIONS[kind]}' in docs/troubleshooting.md: {sorted(missing)}"


def test_the_core_codes_are_listed():
    everywhere = set().union(*map(listed, SECTIONS))
    assert not CORE_CODES - RENAMED - everywhere


def test_no_code_is_made_up():
    source = "\n".join(
        p.read_text(encoding="utf-8") for p in (ROOT / "src" / "hillab").rglob("*.py")
    )
    unknown = {
        c
        for kind in SECTIONS
        for c in listed(kind)
        if f'"{c}"' not in source and c != "not_supported"
    }
    assert not unknown
