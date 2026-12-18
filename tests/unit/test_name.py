"""The project is HIL Lab (`hillab`); its old name stays only in the records of its history."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OLD = "jig" + "works"  # spelled in two parts, so this file doesn't name it
# what records history: past decisions, audits, evidence, earlier phase and milestone plans
HISTORICAL = (
    "notes/decisions/",
    "notes/audits/",
    "notes/evidence/",
    "notes/plans/implementation_plan.md",
    "notes/plans/m4_plan.md",
    "notes/plans/m5_plan.md",
    "notes/plans/phase2a_plan.md",
    "notes/plans/phase2b_plan.md",
    "notes/plans/phase3_plan.md",
    "docs/name.md",  # the announcement: what each old name became
)
# the announcement may say what the name was
ANNOUNCED = re.compile(rf"{OLD} is now HIL Lab|formerly {OLD}", re.IGNORECASE)


def _tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    return [p for p in out.decode().split("\0") if p]


def test_the_old_name_is_only_in_history():
    found: list[str] = []
    for rel in _tracked():
        if rel.startswith(HISTORICAL):
            continue
        if OLD in rel.lower():
            found.append(f"{rel}: in its path")
            continue
        path = ROOT / rel
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue  # binary
        text = data.decode("utf-8", errors="replace")
        if rel == "CHANGELOG.md":  # released entries are history: only Unreleased is checked
            text = re.split(r"\n## (?!Unreleased)", text, maxsplit=1)[0]
        for n, line in enumerate(text.splitlines(), 1):
            if OLD in ANNOUNCED.sub("", line).lower():
                found.append(f"{rel}:{n}: {line.strip()[:100]}")
    assert not found, "the old name, outside the records of history:\n" + "\n".join(found)
