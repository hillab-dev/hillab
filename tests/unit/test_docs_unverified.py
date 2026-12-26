"""scripts/docs_unverified.py finds what the docs say is unverified, and what a change does to it."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "docs_unverified", ROOT / "scripts/docs_unverified.py"
)
assert spec and spec.loader
du = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = du  # dataclasses look their module up
spec.loader.exec_module(du)


def found(text: str, page: str = "docs/page.md") -> list[tuple[int, str]]:
    return [(s.line, s.text) for s in du.matches(page, text)]


@pytest.mark.parametrize(
    "sentence",
    [
        "Not yet verified: a Raspberry Pi 5.",
        "This part is unverified.",
        "Balena is untested.",
        "It hasn't been tried on a Mac.",
        "It has not been tried on a Mac.",
        "Nobody has tried it.",
        "It has never run on a board.",
        "The command is not run on a bench host.",
        "It wasn't checked against that list.",
        "No test runs an agent through a proxy.",
        "No measurement exists over a WAN.",
        "Macs have had little testing.",
        "Experimental: needs a board.",
    ],
)
def test_the_wordings(sentence):
    assert found(sentence) == [(1, sentence)]


@pytest.mark.parametrize(
    "sentence",
    [
        "A verified push makes the daemon poll.",
        "The job is retried on a sibling.",
        "Tested on boards and in QEMU.",
        "The coordinator runs no test code.",
        "It must never run on the coordinator.",
        "You're lost, or you haven't run `hil init`.",
        "Unknown keys are refused.",
    ],
)
def test_other_uses_of_the_words(sentence):
    assert found(sentence) == []


def test_a_statement_across_a_line_break_has_the_line_it_starts_on():
    assert found("First line.\nWorks on Linux. Not yet\nverified: a Mac running it.") == [
        (2, "Not yet verified: a Mac running it.")
    ]


def test_a_short_statement_comes_with_the_sentence_before():
    assert found("Use a proxy. Not yet verified.") == [(1, "Use a proxy. Not yet verified.")]


def test_a_list_is_part_of_the_statement_that_introduces_it():
    assert found("Not yet verified:\n\n- one\n- two\n\nMore.") == [
        (1, "Not yet verified: one; two")
    ]


def test_a_warning_box_is_one_statement():
    text = '!!! warning "Windows: not yet verified"\n\n    Untested on [WSL2](x.md).\n\nAfter.'
    assert found(text) == [(1, "Windows: not yet verified / Untested on WSL2.")]


def test_code_and_comments_are_skipped():
    assert found("```sh\n# untested\n```\n<!-- untested\nuntested -->\nFine.\n\nUntested.") == [
        (8, "Untested.")
    ]


def test_a_table_cell_comes_with_its_row_and_column():
    table = "| Role | Mac |\n| --- | --- |\n| Agent | Experimental |\n| Experimental | Meaning |"
    assert found(table) == [(3, "Agent (Mac): Experimental")]


def test_the_support_page_is_the_place_for_them():
    assert "docs/platform-support.md" not in du.pages()


def test_html_text_is_read_without_its_markup():
    html = "<script>untested</script>\n<p>One.</p>\n<p>It is\n<b>untested</b>.</p>"
    assert found(html, "website/index.html") == [(4, "It is untested.")]


def test_moving_or_rewrapping_a_statement_is_no_change():
    before = du.matches("docs/page.md", "Not yet verified: a Mac.\n\nUntested on a Pi.")
    after = du.matches("docs/page.md", "New.\n\nNot yet\nverified: a Mac.\n\nUntested on a Mac.")
    assert [s.text for s in du.missing_from(after, before)] == ["Untested on a Mac."]
    assert [s.text for s in du.missing_from(before, after)] == ["Untested on a Pi."]
    text = du.report(after, before)
    assert "2 on 1 pages, 2 before this change." in text
    assert "## New or reworded (1)" in text
    assert "## Removed or reworded (1)" in text


def test_a_comment_has_the_changes_only_and_mentions_nobody():
    now = du.matches("docs/page.md", "Untested by @someone with `a@b`.")
    text = du.without_mentions(du.report(now, [], changes_only=True))
    assert "## New or reworded (1)" in text
    assert "## All of them" not in text
    assert "@\u200bsomeone with `a@b`" in text


def test_an_annotation_stays_one_command():
    s = du.Statement("docs/a,b.md", 3, "", "100% untested")
    assert du.annotation(s) == (
        "::notice file=docs/a%2Cb.md,line=3,title=Unverified statement::100%25 untested"
    )


def test_every_ignored_entry_still_matches_something():
    statements = [s for page, text in du.pages().items() for s in du.matches(page, text)]
    stale = [
        (page, part)
        for page, part in du.IGNORED
        if not any(s.page == page and part in s.text for s in statements)
    ]
    assert not stale, f"remove these from IGNORED in scripts/docs_unverified.py: {stale}"
