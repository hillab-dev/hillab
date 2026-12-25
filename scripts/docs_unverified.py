#!/usr/bin/env python3
"""Find what the docs say hasn't been verified, and report it.

    python scripts/docs_unverified.py                      # every statement, as Markdown
    python scripts/docs_unverified.py --base origin/main   # and what changed since then

Reads the published pages: README.md, CONTRIBUTING.md, docs/ and the landing page. A statement is
a sentence, a table cell or a warning box that says something is unverified, in any of the
wordings in WORDING or with one of the statuses in STATUS. Text is matched across line breaks,
and code blocks are skipped. IGNORED lists what matches and isn't such a statement.

docs.yml runs this on every change to the docs and puts the report in the run's summary. It only
reports: an unverified statement never fails the check. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = re.compile(r"README\.md|CONTRIBUTING\.md|docs/[^/]+\.md|website/index\.html")
# A record of past releases, not a claim about this one.
SKIPPED_PAGES = {"docs/changelog.md"}

NOT = r"(?:not|never|nobody has|no one has|\w+n['\u2019]t)"
DONE = r"(?:verified|tested|tried|proven|confirmed|validated|exercised)"
WORDING = re.compile(
    "|".join(
        [
            r"\bun-?(?:verified|tested|tried|proven|confirmed|validated)\b",
            # "not yet verified", "hasn't been tried", "nobody has fully tested"
            # (but not "if you haven't tested", which is about the reader)
            rf"(?<!\byou )\b{NOT}(?: (?:yet|been|ever|fully|independently|actually))* {DONE}\b",
            # "checked" and "run" mostly say what HIL Lab does, so they need more around them
            r"\b(?:not yet(?: been)?|(?:has|have)(?:n['\u2019]t| not| never) been|was(?:n['\u2019]t| not)) checked\b",
            r"(?<!\byou )\b(?:has|have)(?:n['\u2019]t| not| never)(?: yet| ever)? (?:been )?run\b",
            r"\b(?:nobody|no one) has (?:ever )?run\b",
            r"\bnot(?: yet)? run on an?\b",
            r"\bno tests? (?:runs?|covers?|exercises?|behind)\b",
            r"\bno (?:recorded )?(?:evidence|measurements?)\b",
            r"\blittle testing\b",
            r"\b(?:Linux|macOS|Windows|WSL2) is unknown\b",
            r"\bTODO[-: ]*verify\b",
        ]
    ),
    re.I,
)
# The statuses docs/platform-support.md and docs/instruments.md define, capitalised as they are
# there. "Unknown" and "Implemented" are ordinary words elsewhere.
STATUS = re.compile(r"\b(?:Unknown|Implemented|Experimental)\b")
EXPERIMENTAL = re.compile(r"\bExperimental\b")
STATUS_PAGES = {"docs/platform-support.md", "docs/instruments.md"}

# (page, part of the statement): matches that don't say something is unverified.
# tests/unit/test_docs_unverified.py fails when one no longer matches anything.
IGNORED = {
    ("CONTRIBUTING.md", "Where the docs describe something nobody has run"),
    ("docs/concepts.md", "untested code can't slip through as passed"),
    ("docs/identity.md", "An unverified email is never used as a login"),
    # what the statuses mean, not a use of them
    ("docs/instruments.md", "The State column says Proven"),
    ("docs/platform-support.md", "Unknown (Meaning): Nobody has tried it"),
    ("docs/platform-support.md", "Experimental means Implemented"),
    ("docs/platform-support.md", "A row is only as good as its status"),
}

FENCE = re.compile(r"\s*(?:>\s*)?(`{3,}|~{3,})")
HEADING = re.compile(r"#{1,6}\s+(.*?)\s*#*$")
BOX = re.compile(r"(?:!!!|\?\?\?\+?)\s+[\w -]+?(?:\"(.*)\")?\s*$")
ITEM = re.compile(r"(?:[-*+]|\d+[.)])\s+")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z`*\[])")


@dataclass
class Block:
    """A paragraph, list item, heading, box title or table cell, with the line each part is on."""

    kind: str
    indent: int
    section: str
    lines: list[tuple[int, str]] = field(default_factory=list)
    label: str = ""  # a table cell's row and column
    names_row: bool = False  # the first cell of a table row

    @property
    def text(self) -> str:
        return " ".join(t for _, t in self.lines)

    def line_at(self, offset: int) -> int:
        for number, text in self.lines:
            if offset <= len(text):
                return number
            offset -= len(text) + 1
        return self.lines[-1][0]


@dataclass(frozen=True)
class Statement:
    page: str
    line: int
    section: str
    text: str


def _blank(m: re.Match[str]) -> str:
    return "\n" * m.group().count("\n")


def _html_to_text(html: str) -> str:
    """The page's text on the lines it was on, with a blank line where a block element ends."""
    html = re.sub(r"<!--.*?-->|<(script|style|svg)\b.*?</\1>", _blank, html, flags=re.S | re.I)
    out = []
    for line in html.split("\n"):
        ends = re.search(r"</(?:p|li|h\d|div|td|th|figcaption|section|title)>", line, re.I)
        out.append(re.sub(r"<[^>]*>?", "", line).strip() + ("\0" if ends else ""))
    return "\n".join(out)


def _without_code(text: str) -> str:
    """Fenced blocks and HTML comments blanked, line numbers kept."""
    out: list[str] = []
    fence = ""
    for line in text.split("\n"):
        m = FENCE.match(line)
        if fence:
            if m and m[1].startswith(fence) and not line[m.end() :].strip():
                fence = ""
            out.append("")
        elif m:
            fence = m[1]
            out.append("")
        else:
            out.append(line)
    return re.sub(r"<!--.*?-->", _blank, "\n".join(out), flags=re.S)


def _cells(row: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\\)\|", row.strip().strip("|"))]


def _blocks(text: str) -> list[Block]:
    blocks: list[Block] = []
    section = ""
    header: list[str] | None = None
    current: Block | None = None
    for number, raw in enumerate(text.split("\n"), 1):
        ends = raw.endswith("\0")
        line = re.sub(r"^\s*>\s?", "", raw.rstrip("\0")).replace("**", "")
        body = line.strip()
        indent = len(line) - len(line.lstrip())
        if not body.startswith("|"):
            header = None
        if not body:
            current = None
        elif m := HEADING.match(body):
            section = _plain(re.sub(r"\s*\{[^}]*\}$", "", m[1]))
            blocks.append(Block("heading", indent, section, [(number, m[1])]))
            current = None
        elif m := BOX.match(body):
            blocks.append(Block("box", indent, section, [(number, m[1] or "")]))
            current = None
        elif body.startswith("|"):
            current = None
            cells = _cells(body)
            if header is None:
                header = cells
            elif not re.fullmatch(r"[\s|:-]+", body):
                for i, cell in enumerate(cells):
                    column = header[i] if i < len(header) else ""
                    label = f"{cells[0]} ({column})" if i else column
                    blocks.append(Block("cell", indent, section, [(number, cell)], label, i == 0))
        elif m := ITEM.match(body):
            current = Block("item", indent, section, [(number, body[m.end() :])])
            blocks.append(current)
        elif current:
            current.lines.append((number, body))
        else:
            current = Block("text", indent, section, [(number, body)])
            blocks.append(current)
        if ends:
            current = None
    return blocks


def _plain(text: str) -> str:
    """Without link targets, which are noise in a report and relative to the page."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def _sentences(text: str) -> Iterator[tuple[int, str]]:
    start = 0
    for m in SENTENCE_END.finditer(text):
        yield start, text[start : m.start()]
        start = m.end()
    yield start, text[start:]


def matches(page: str, text: str) -> list[Statement]:
    """Every match in a page, the IGNORED ones included."""
    status = STATUS if page in STATUS_PAGES else EXPERIMENTAL
    source = _html_to_text(text) if page.endswith(".html") else _without_code(text)
    blocks = _blocks(source)
    found: list[Statement] = []
    i = 0
    while i < len(blocks):
        block = blocks[i]
        i += 1
        sentences = [(0, block.text)] if block.kind == "cell" else list(_sentences(block.text))
        previous = -2  # the last sentence that matched
        for n, (start, sentence) in enumerate(sentences):
            m = WORDING.search(sentence)
            if not m and not block.names_row:  # a row called "Unknown" defines it
                m = status.search(sentence)
            if not m:
                continue
            if previous == n - 1 and len(sentence.split()) < 8:
                continue  # "Not yet verified." after a sentence that says so already
            previous = n
            said = sentence
            if block.kind == "box":
                # The title covers what's in the box: one statement.
                while i < len(blocks) and blocks[i].indent > block.indent:
                    said += " / " + blocks[i].text
                    i += 1
            elif n == len(sentences) - 1 and sentence.endswith(":"):
                items = []
                while i < len(blocks) and blocks[i].kind == "item":
                    items.append(blocks[i].text)
                    i += 1
                said += " " + "; ".join(items)
            elif n and len(sentence.split()) < 8 and ":" not in sentence:
                # "Not yet verified." says nothing without the sentence before it.
                said = sentences[n - 1][1] + " " + sentence
            if block.label:
                said = f"{block.label}: {said}"
            line = block.line_at(start + m.start())
            found.append(Statement(page, line, block.section, _plain(said)))
    return found


def ignored(s: Statement) -> bool:
    return any(s.page == page and part in s.text for page, part in IGNORED)


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, encoding="utf-8"
    ).stdout


def pages(ref: str | None = None) -> dict[str, str]:
    """The published pages by path, from the working tree or from a commit."""
    if ref:
        names = _git("ls-tree", "-r", "--name-only", "-z", ref).split("\0")
    else:
        found = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "website/index.html"]
        found += (ROOT / "docs").glob("*.md")
        names = [p.relative_to(ROOT).as_posix() for p in found if p.exists()]
    names = sorted(n for n in names if PAGES.fullmatch(n) and n not in SKIPPED_PAGES)
    if ref:
        return {n: _git("show", f"{ref}:{n}") for n in names}
    return {n: (ROOT / n).read_text(encoding="utf-8") for n in names}


def collect(ref: str | None = None) -> list[Statement]:
    return [s for page, text in pages(ref).items() for s in matches(page, text) if not ignored(s)]


def missing_from(these: list[Statement], others: list[Statement]) -> list[Statement]:
    """The statements in `these` that `others` lacks. Moving or rewrapping one isn't a change."""
    left = Counter((s.page, s.text) for s in others)
    out = []
    for s in these:
        if left[s.page, s.text]:
            left[s.page, s.text] -= 1
        else:
            out.append(s)
    return out


def _entry(s: Statement, url: str, *, page: bool) -> str:
    place = f"{s.page}:{s.line}" if page else f"line {s.line}"
    if url:
        place = f"[{place}]({url}/{s.page}?plain=1#L{s.line})"
    section = f" ({s.section})" if s.section else ""
    return f"- {place}{section}: {s.text}"


def without_mentions(text: str) -> str:
    """Text that notifies nobody when it's posted: a zero-width space after each @ outside code."""
    parts = re.split(r"(`[^`]*`)", text)
    return "".join(p if p.startswith("`") else p.replace("@", "@\u200b") for p in parts)


def report(
    now: list[Statement],
    before: list[Statement] | None,
    url: str = "",
    *,
    changes_only: bool = False,
) -> str:
    by_page: dict[str, list[Statement]] = {}
    for s in now:
        by_page.setdefault(s.page, []).append(s)
    out = ["# Unverified statements in the docs", ""]
    total = f"{len(now)} on {len(by_page)} pages"
    if before is None:
        out += [f"{total}.", ""]
    else:
        added, gone = missing_from(now, before), missing_from(before, now)
        out += [f"{total}, {len(before)} before this change.", ""]
        if not added and not gone:
            out += ["This change adds and removes none.", ""]
        if added:
            out += [f"## New or reworded ({len(added)})", ""]
            out += [*(_entry(s, url, page=True) for s in added), ""]
        if gone:
            # Lines are the old version's, so these aren't linked.
            out += [f"## Removed or reworded ({len(gone)})", ""]
            out += [*(_entry(s, "", page=True) for s in gone), ""]
    if changes_only:
        return "\n".join(out)
    out += ["## All of them", ""]
    for page, statements in by_page.items():
        out += ["<details>", f"<summary>{page} ({len(statements)})</summary>", ""]
        out += [*(_entry(s, url, page=False) for s in statements), "", "</details>", ""]
    return "\n".join(out)


def annotation(s: Statement) -> str:
    """A GitHub workflow command that shows the statement on the pull request's diff."""

    def escape(value: str) -> str:
        return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")

    page = escape(s.page).replace(":", "%3A").replace(",", "%2C")
    return f"::notice file={page},line={s.line},title=Unverified statement::{escape(s.text)}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Report what the docs say hasn't been verified.")
    parser.add_argument("--base", metavar="REF", help="also report what changed since this commit")
    parser.add_argument("--output", type=Path, help="append the report to this file, not stdout")
    parser.add_argument(
        "--annotate", action="store_true", help="print GitHub annotations for new statements"
    )
    parser.add_argument(
        "--changes-only",
        action="store_true",
        help="leave out the full list, and @mentions (for a comment); needs --base",
    )
    args = parser.parse_args()
    if args.changes_only and not args.base:
        parser.error("--changes-only needs --base")

    now = collect()
    before = None
    if args.base:
        try:
            before = collect(args.base)
        except subprocess.CalledProcessError as e:
            sys.exit(f"can't read the docs at {args.base}: {e.stderr.strip()}")
    env = os.environ
    url = ""
    if "GITHUB_REPOSITORY" in env and "GITHUB_SHA" in env:
        server = env.get("GITHUB_SERVER_URL", "https://github.com")
        url = f"{server}/{env['GITHUB_REPOSITORY']}/blob/{env['GITHUB_SHA']}"
    text = report(now, before, url, changes_only=args.changes_only)
    if args.changes_only:
        text = without_mentions(text)
    if args.output:
        with args.output.open("a", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text)
    if args.annotate and before is not None:
        for s in missing_from(now, before):
            print(annotation(s))


if __name__ == "__main__":
    main()
