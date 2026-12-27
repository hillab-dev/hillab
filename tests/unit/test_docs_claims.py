"""The docs name only commands and drivers that exist.

Scans README.md, CONTRIBUTING.md and docs/ (not the changelog: released entries are a record of
their time) for ``hil <command> [<subcommand>]`` (or ``hillab ...``) in code spans and blocks,
and for ``driver: <name>`` in YAML snippets, and checks each against the CLI and the driver
registry. A page that names the CLI as ``hil`` says once, at its first mention, that ``hil`` is
an alias for ``hillab``. Every page describes itself and is in the index for AI assistants.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import typer.main

ROOT = Path(__file__).resolve().parents[2]
SKIP_FILES = {"changelog.md"}


def _doc_files() -> list[Path]:
    files = [ROOT / "README.md", ROOT / "CONTRIBUTING.md"]
    for p in sorted((ROOT / "docs").rglob("*.md")):
        if p.name in SKIP_FILES:
            continue
        files.append(p)
    return files


def _code(text: str) -> str:
    """Only code: fenced blocks and inline spans."""
    blocks = re.findall(r"```[^\n]*\n(.*?)```", text, flags=re.S)
    spans = re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text, flags=re.S))
    return "\n".join(blocks + spans)


def _cli_tree() -> dict[str, set[str] | None]:
    import hillab.cli as cli

    group = typer.main.get_group(cli.app)
    tree: dict[str, set[str] | None] = {}
    for name, cmd in group.commands.items():
        subs = getattr(cmd, "commands", None)
        tree[name] = set(subs) if subs is not None else None
    return tree


def _driver_names() -> set[str]:
    from hillab.station.drivers import registry

    return {d.name for d in registry.drivers()}


WORD = r"[a-z][a-z0-9-]*"
CMD = re.compile(rf"(?<![\w/.-])(?:hillab|hil)[ \t]+({WORD})(?:[ \t]+({WORD}))?")
# What may stand before a command on its line: nothing, a prompt, a shell operator, or a
# command that runs another (sudo -u hillab, uv run). Not "from hillab import", nor a
# container named hillab (docker exec hillab ...).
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
            missing.append(f"{where}: hil {top}")
            continue
        subs = tree[top]
        # a group's second word must be one of its commands, unless the group runs on its own
        # (agent) and the word is an argument
        if subs and sub and sub not in subs and top not in {"agent"}:
            missing.append(f"{where}: hil {top} {sub}")
    assert not missing, "docs name commands that don't exist:\n" + "\n".join(sorted(set(missing)))


# Pages whose examples name drivers a reader would write, not HIL Lab's own.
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


# `hil` used as the command: `hil` in a code span, or `hil` and then a command, an option or
# `<command>`. Not tests/hil/, hil.yml, a CI job named `hil:` or `uvx --from hillab hil`.
HIL_USE = re.compile(r"(?<![\w/.-])hil(?=`|[ \t]+(?:[a-z<]|--?[a-z]))")
HIL_ALIAS = re.compile(r"`hil`[,\s(]*(?:is\s+)?\(?an\s+alias\s+for\s+`hillab`")


def test_pages_say_hil_is_an_alias_once():
    """The docs call the CLI `hil`; each page says once, where it first does, that it's `hillab`."""
    wrong = []
    for p in [*_doc_files(), ROOT / "website" / "index.html"]:
        if "_plans" in p.parts:  # not published
            continue
        text = re.sub(r"</?code>", "`", p.read_text())
        uses = [m.start() for m in HIL_USE.finditer(text)]
        aliases = [m.start() for m in HIL_ALIAS.finditer(text)]
        where = str(p.relative_to(ROOT))
        if not uses:
            continue
        if len(aliases) != 1:
            wrong.append(
                f"{where}: says `hil` is an alias for `hillab` {len(aliases)} times, not once"
            )
        elif aliases[0] - uses[0] > 120:
            line = text.count("\n", 0, uses[0]) + 1
            wrong.append(
                f"{where}:{line}: first names `hil` before saying it's an alias for `hillab`"
            )
    assert not wrong, "\n".join(wrong)


def test_every_page_starts_with_its_own_description():
    """Search results, link previews and llms.txt show it."""
    seen: dict[str, str] = {}
    wrong = []
    for p in sorted((ROOT / "docs").glob("*.md")):
        m = re.match(r"---\ndescription: (.+)\n---\n", p.read_text(encoding="utf-8"))
        if not m:
            wrong.append(f"{p.name}: doesn't start with a description")
        elif len(m[1]) > 160 or '"' in m[1] or ": " in m[1]:
            wrong.append(f"{p.name}: over 160 characters, or has a double quote or a colon in it")
        elif m[1] in seen:
            wrong.append(f"{p.name}: has the description of {seen[m[1]]}")
        else:
            seen[m[1]] = p.name
    assert not wrong, "\n".join(wrong)


def test_the_index_for_assistants_has_every_page():
    config = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    nav = re.findall(r"^ +- [^\n]+: (\S+\.md)$", config, flags=re.M)
    listed = re.findall(r"^ +- (\S+\.md)$", config, flags=re.M)
    assert nav and listed == nav, "mkdocs.yml: list the same pages, in order, in nav and llmstxt"
