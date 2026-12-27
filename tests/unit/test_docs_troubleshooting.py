"""docs/troubleshooting.md lists every failure code, under whose fault it is."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from hillab import secrets
from hillab.testkit.diagnosers import CORE_CODES, STATION_CODES

ROOT = Path(__file__).resolve().parents[2]
PAGE = (ROOT / "docs" / "troubleshooting.md").read_text(encoding="utf-8")
NOT_ALLOWED = "Jobs that weren't allowed to run"
NOTES = "Notes that aren't failures"
SECTIONS = {
    "code": ("Your code",),
    "test": ("The test, the plan or the setup",),
    "station": ("The lab",),
    "info": (NOT_ALLOWED, NOTES),
}
# why a job can't have its secrets, or a worker: kind info, and the job is broken
REFUSALS = {
    secrets.UNKNOWN,
    secrets.NOT_BOUND,
    secrets.MISSING,
    secrets.NOT_CONFIGURED,
    secrets.REFUSED,
    "audit_unavailable",
    "no_worker",
}
# an oeqa test records these as the station's; what to do is the same, so they're listed once
SAME_ADVICE = {"bad_config", "no_results", "runtime_unavailable"}
# raised inside HIL Lab and recorded as another code, by STATION_CODES
RENAMED = {code for code, (shown, _) in STATION_CODES.items() if shown != code}


def listed(*titles: str) -> set[str]:
    section = "".join(PAGE.split(f"\n## {t}\n")[1].split("\n## ")[0] for t in titles)
    firsts = re.findall(r"^\| (`[^|]+) \|", section, re.M)
    return {code for cell in firsts for code in re.findall(r"`([a-z_]+)`", cell)}


def _strings(node: ast.expr | None) -> list[str]:
    """A literal's value, or both values of ``a if x else b``."""
    if isinstance(node, ast.IfExp):
        return _strings(node.body) + _strings(node.orelse)
    return [node.value] if isinstance(node, ast.Constant) and isinstance(node.value, str) else []


def recorded() -> set[tuple[str, str]]:
    """(code, kind) of every diagnosis the source writes with a literal code and kind."""
    found = {pair for pair in STATION_CODES.values()} | {(c, "info") for c in REFUSALS}
    for path in (ROOT / "src" / "hillab").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            args = {k.arg: k.value for k in node.keywords}
            if name == "DiagnosisRecord":
                kinds = _strings(args.get("kind"))
                found |= {(c, k) for c in _strings(args.get("code")) for k in kinds}
            elif name == "_broken":  # the build's (kind test) and oeqa's, which names the kind
                words = [s for a in node.args for s in _strings(a) if re.fullmatch("[a-z_]+", s)]
                kinds = [w for w in words if w in SECTIONS] or ["test"]
                found |= {(c, kinds[0]) for c in words if c not in SECTIONS}
            elif name == "BootFailed" and node.args:
                found |= {(c, "station") for c in _strings(node.args[0])}
    return found


def test_the_scan_finds_codes():
    assert {
        ("build_failed", "code"),
        ("hang_confirmed", "code"),
        ("kernel_panic", "station"),
        ("runtime_unavailable", "test"),
        ("boot_failed", "station"),
        ("secret_unknown", "info"),
    } <= recorded()


@pytest.mark.parametrize("kind", SECTIONS)
def test_every_code_is_listed_under_its_kind(kind: str):
    missing = {c for c, k in recorded() if k == kind} - listed(*SECTIONS[kind])
    if kind == "station":
        missing -= SAME_ADVICE
    assert not missing, f"add to {SECTIONS[kind]} in docs/troubleshooting.md: {sorted(missing)}"


def test_what_stops_a_job_is_not_called_a_note():
    assert listed(NOT_ALLOWED) >= REFUSALS
    assert not REFUSALS & listed(NOTES)


def everywhere() -> set[str]:
    return listed(*(title for titles in SECTIONS.values() for title in titles))


def test_the_core_codes_are_listed():
    assert not CORE_CODES - RENAMED - everywhere()


def test_no_code_is_made_up():
    source = "\n".join(
        p.read_text(encoding="utf-8") for p in (ROOT / "src" / "hillab").rglob("*.py")
    )
    assert not {c for c in everywhere() if f'"{c}"' not in source}
