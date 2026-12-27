"""The Markdown copies of the docs keep what tabs and boxes say (docs/hooks/markdown_copy.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from bs4 import BeautifulSoup

SCRIPT = Path(__file__).parents[2] / "docs" / "hooks" / "markdown_copy.py"
spec = importlib.util.spec_from_file_location("docs_markdown_copy", SCRIPT)
assert spec is not None and spec.loader is not None
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


def tabs(**blocks: str) -> str:
    return (
        '<div class="tabbed-set tabbed-alternate">'
        + '<input type="radio">' * len(blocks)
        + '<div class="tabbed-labels">'
        + "".join(f"<label>{name}</label>" for name in blocks)
        + '</div><div class="tabbed-content">'
        + "".join(f'<div class="tabbed-block">{block}</div>' for block in blocks.values())
        + "</div></div>"
    )


def lines(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    script.preprocess(soup, "page/index.md")
    return list(soup.stripped_strings)


def test_each_tab_is_named_above_its_content():
    page = tabs(Linux="<p>apt</p>", Windows=tabs(uv="<p>winget</p>", pip="<p>py</p>"))
    assert lines(page) == ["Linux:", "apt", "Windows:", "uv:", "winget", "pip:", "py"]


def test_a_box_keeps_its_title_and_screen_only_parts_go():
    page = (
        '<h2>Install<a class="headerlink" href="#install">#</a></h2>'
        '<div class="admonition note"><p class="admonition-title">Note</p><p>Text</p></div>'
        "<svg><text>drawn</text></svg>"
    )
    assert lines(page) == ["Install", "Note", "Text"]


def test_a_diagram_becomes_its_mermaid_text_once():
    page = (
        '<figure><svg data-diagram="verdict"><text>wide</text></svg>'
        '<svg data-diagram="verdict"><text>narrow</text></svg>'
        "<figcaption>Kinds</figcaption></figure>"
    )
    source = (SCRIPT.parents[1] / "diagrams" / "verdict.mmd").read_text(encoding="utf-8")
    assert lines(page) == [source.strip(), "Kinds"]


def test_terms_and_a_drawn_title_become_text():
    page = (
        '<h1><img alt="HIL Lab" src="light.svg"> <img alt="HIL Lab" src="dark.svg"></h1>'
        "<dl><dt>Plan</dt><dd><p>What to test.</p><p>One per repo.</p></dd></dl>"
    )
    assert lines(page) == ["HIL Lab", "Plan", "What to test.", "One per repo."]
    soup = BeautifulSoup(page, "html.parser")
    script.preprocess(soup, "page/index.md")
    assert not soup.select("dl, dt, dd, img")
