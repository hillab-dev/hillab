"""Prepare a page for its Markdown copy (mkdocs.yml, llmstxt): what only makes sense on screen goes.

Tabs become their names in bold, each above its own content. Without them, a reader of the copy
can't tell the Windows command from the Linux one. Diagrams become the Mermaid text they're drawn
from.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

DIAGRAMS = Path(__file__).resolve().parents[1] / "diagrams"

# Heading permalinks and pictures.
SCREEN_ONLY = "a.headerlink, img, svg"


def preprocess(soup: Any, output: str) -> None:
    """Change ``soup``, a page's BeautifulSoup, in place. The plugin calls this for each page."""

    def bold(name: str) -> Any:
        line = soup.new_tag("p")
        line.append(soup.new_tag("strong"))
        line.strong.string = name
        return line

    for tabs in soup.select(".tabbed-set"):
        # direct children only: a tab may hold tabs of its own
        labels = tabs.select(":scope > .tabbed-labels > label")
        blocks = tabs.select(":scope > .tabbed-content > .tabbed-block")
        for label, block in zip(labels, blocks, strict=True):
            block.insert(0, bold(f"{label.get_text(strip=True)}:"))
        for control in tabs.select(":scope > input, :scope > .tabbed-labels"):
            control.decompose()
    for title in soup.select(".admonition-title, summary"):
        title.replace_with(bold(title.get_text(strip=True)))
    # Markdown has no definition lists: a term becomes a bold line, its definition what follows.
    for term in soup.select("dl > dt"):
        term.replace_with(bold(term.get_text(strip=True)))
    for wrapper in soup.select("dl > dd, dl"):
        wrapper.unwrap()
    # The home page's title is the wordmark, one picture for light and one for dark.
    for title in soup.select("h1:has(> img)"):
        title.string = title.img["alt"]
    # A diagram is there once per layout, and all but the first go with the other pictures.
    for figure in soup.select("figure:has(svg[data-diagram])"):
        svg = figure.select_one("svg[data-diagram]")
        name = svg["data-diagram"]
        source = DIAGRAMS / f"{name}.mmd"
        block = soup.new_tag("pre", attrs={"class": "language-mermaid"})
        block.append(soup.new_tag("code"))
        block.code.string = source.read_text(encoding="utf-8")
        svg.replace_with(block)
    for element in soup.select(SCREEN_ONLY):
        element.decompose()
