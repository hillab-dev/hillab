#!/usr/bin/env python3
"""The support tables in docs/platform-support.md, made from support.yaml.

    uv run python scripts/support_tables.py          # rewrite the tables
    uv run python scripts/support_tables.py --check  # only say whether they're current (a test does this)

Each table goes between ``<!-- support:<name> -->`` and ``<!-- /support:<name> -->``. They are in
the page itself, not made by MkDocs, so that the page also reads right on GitHub.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "support.yaml"
PAGE = ROOT / "docs" / "platform-support.md"
STATUS = {"tested": "Tested", "untested": "Untested", "unsupported": "Not supported"}
DRIVER_STATUS = {"tested": "Tested", "experimental": "Experimental"}
BLOCK = re.compile(r"(<!-- support:(\w+) -->\n).*?(<!-- /support:\2 -->)", re.S)


def load() -> dict[str, Any]:
    return YAML(typ="safe").load(DATA.read_text(encoding="utf-8"))


def cell(value: str | dict[str, str], words: dict[str, str] = STATUS) -> str:
    """A status as the page says it: "Tested", or "Tested. BabbleSim needs x86-64"."""
    if isinstance(value, str):
        return words[value]
    return f"{words[value['status']]}. {value['note']}"


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = [header, ["---"] * len(header), *rows]
    return "\n" + "".join(f"| {' | '.join(line)} |\n" for line in lines) + "\n"


def tables(data: dict[str, Any]) -> dict[str, str]:
    def by_system(rows: list[dict[str, Any]], first: str) -> str:
        return table(
            [first, "Linux", "macOS", "Windows 11"],
            [[r["role"], *(cell(r[s]) for s in ("linux", "macos", "windows"))] for r in rows],
        )

    def code(names: list[str]) -> str:
        return ", ".join(f"`{n}`" for n in names)

    return {
        "roles": by_system(data["roles"], "Role"),
        "targets": by_system(data["targets"], "Builds and emulation"),
        "boards": table(
            ["Board", "Platform", "Flash drivers", "Bench host"],
            [
                [b["name"], b["platform"], code(b["drivers"]), ", ".join(b["hosts"])]
                for b in data["boards"]
            ],
        ),
        "drivers": table(
            ["Capability", "Driver", "For", "Status"],
            [
                [
                    d["slot"],
                    f"[`{d['name']}`](inventory-format.md#{d['name']})",
                    d["for"],
                    cell(d["status"], DRIVER_STATUS),
                ]
                for d in data["drivers"]
            ],
        ),
        "toolchains": table(
            ["Tool", "Tested with", "Needs"],
            [[t["name"], t["tested"], t.get("needs", "-")] for t in data["toolchains"]],
        ),
        "untested": table(["Area", "Untested"], [[u["area"], u["what"]] for u in data["untested"]]),
    }


def filled(page: str, data: dict[str, Any]) -> str:
    """``page`` with every table current. Every table has one place in it, and only those do."""
    made = tables(data)
    names = [m[2] for m in BLOCK.finditer(page)]
    if sorted(names) != sorted(made):
        raise SystemExit(f"{PAGE.name} has places for {sorted(names)}, not {sorted(made)}")
    return BLOCK.sub(lambda m: m[1] + made[m[2]] + m[3], page)


def main() -> int:
    page = PAGE.read_text(encoding="utf-8")
    new = filled(page, load())
    if new == page:
        print("the support tables are current")
        return 0
    if "--check" in sys.argv[1:]:
        print("docs/platform-support.md is behind support.yaml: run scripts/support_tables.py")
        return 1
    PAGE.write_text(new, encoding="utf-8")
    print("docs/platform-support.md updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
