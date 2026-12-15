"""The docs name only commands and drivers that exist (Phase 4 plan, M0; drift audit 8.3).

Scans README.md and docs/ (not the audit, decisions or plans: those are records of their time)
for ``jigworks <command> [<subcommand>]`` in code spans and blocks, and for ``driver: <name>``
in YAML snippets, and checks each against the CLI and the driver registry.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import typer.main

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {"audits", "decisions", "evidence"}
SKIP_FILES = {
    "implementation_plan.md",
    "phase2a_plan.md",
    "phase2b_plan.md",
    "phase3_plan.md",
    "phase4_plan.md",
    "m4_plan.md",
    "m5_plan.md",
    "changelog.md",
    "jigworks_specification.md",  # design: it names commands and drivers not built yet, marked so
}


def _doc_files() -> list[Path]:
    files = [ROOT / "README.md"]
    for p in sorted((ROOT / "docs").rglob("*.md")):
        rel = p.relative_to(ROOT / "docs")
        if rel.parts[0] in SKIP_DIRS or p.name in SKIP_FILES:
            continue
        files.append(p)
    return files


def _code(text: str) -> str:
    """Only code: fenced blocks and inline spans."""
    blocks = re.findall(r"```[^\n]*\n(.*?)```", text, flags=re.S)
    spans = re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text, flags=re.S))
    return "\n".join(blocks + spans)


def _cli_tree() -> dict[str, set[str] | None]:
    import jigworks.cli as cli

    group = typer.main.get_group(cli.app)
    tree: dict[str, set[str] | None] = {}
    for name, cmd in group.commands.items():
        subs = getattr(cmd, "commands", None)
        tree[name] = set(subs) if subs is not None else None
    return tree


def _driver_names() -> set[str]:
    from jigworks.station.drivers import registry

    return {d.name for d in registry.drivers()}


WORD = r"[a-z][a-z0-9-]*"
CMD = re.compile(rf"(?<![\w/.-])jigworks[ \t]+({WORD})(?:[ \t]+({WORD}))?")
# What may stand before a command on its line: nothing, a prompt, a shell operator, or a
# command that runs another (sudo -u jigworks, uv run). Not "from jigworks import", nor a
# container named jigworks (docker exec jigworks ...).
LEAD = re.compile(r"(^|[$&|;(]|\bsudo|\brun|\bsudo -u \S+)\s*$")


def _commands() -> list[tuple[str, str, str | None]]:
    out = []
    for p in _doc_files():
        for line in _code(p.read_text()).splitlines():
            for m in CMD.finditer(line):
                if LEAD.search(line[: m.start()]):
                    out.append((str(p.relative_to(ROOT)), m.group(1), m.group(2)))
    return out


@pytest.mark.plugin("audit")
def test_docs_name_only_existing_commands():
    tree = _cli_tree()
    missing = []
    for where, top, sub in _commands():
        if top not in tree:
            missing.append(f"{where}: jigworks {top}")
            continue
        subs = tree[top]
        # a group's second word must be one of its commands, unless the group runs on its own
        # (agent) and the word is an argument
        if subs and sub and sub not in subs and top not in {"agent"}:
            missing.append(f"{where}: jigworks {top} {sub}")
    assert not missing, "docs name commands that don't exist:\n" + "\n".join(sorted(set(missing)))


# Pages whose examples name drivers a reader would write, not Jigworks's own.
HYPOTHETICAL_DRIVERS = {"writing-drivers.md"}


def test_docs_name_only_existing_drivers():
    known = _driver_names()
    missing = []
    for p in _doc_files():
        if p.name in HYPOTHETICAL_DRIVERS:
            continue
        for m in re.finditer(r"\bdriver:\s*([a-z0-9_]+)", _code(p.read_text())):
            if m.group(1) not in known:
                missing.append(f"{p.relative_to(ROOT)}: driver {m.group(1)}")
    assert not missing, "docs name drivers that don't exist:\n" + "\n".join(sorted(set(missing)))


@pytest.mark.parametrize("name", ["uhubctl", "serial", "west", "pyocd", "esptool", "recovery"])
def test_driver_scan_finds_the_builtins(name):
    assert name in _driver_names()


def test_scans_are_not_vacuous():
    found = {(top, sub) for _, top, sub in _commands()}
    assert ("lab", "check") in found and ("submit", None) in {(t, None) for t, _ in found}
    assert len(found) > 30
    drivers = [
        m.group(1)
        for p in _doc_files()
        for m in re.finditer(r"\bdriver:\s*([a-z0-9_]+)", _code(p.read_text()))
    ]
    assert len(drivers) > 10
