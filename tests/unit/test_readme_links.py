"""README.md is also the package's page on PyPI, which can't resolve a relative link or image."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

README = Path(__file__).resolve().parents[2] / "README.md"


class _Urls(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in ("href", "src"):
                self.urls.append(value or "")
            elif name == "srcset":  # "a.png 1x, b.png 2x"
                self.urls += [c.split()[0] for c in (value or "").split(",") if c.strip()]


def relative_urls(markdown: str) -> list[str]:
    """Every link or image target, in Markdown or HTML, that only resolves inside the repo."""
    # Rendered first, so that code blocks don't count and reference-style links do.
    html = _Urls()
    html.feed(MarkdownIt("commonmark").enable("table").render(markdown))
    return [u for u in html.urls if not (u.startswith("#") or urlsplit(u).scheme)]


def test_finds_every_kind_of_relative_url() -> None:
    text = """
[a](a.md) ![b](b.png) [c][ref] <a href="/d">d</a>

<picture><source srcset="e.svg 1x, f.svg 2x"><img src="g.svg"></picture>

[ref]: c.md

[ok](#here) [ok](https://hillab.run/) [ok](mailto:a@example.com) `[code](no.md)`

```md
[code](no.md)
```
"""
    assert relative_urls(text) == ["a.md", "b.png", "c.md", "/d", "e.svg", "f.svg", "g.svg"]


def test_readme_has_no_relative_link_or_image() -> None:
    found = relative_urls(README.read_text(encoding="utf-8"))
    assert not found, (
        "These break on PyPI. Use https://github.com/hillab-dev/hillab/blob/main/... for a file "
        "(tree/main/... for a folder) and https://raw.githubusercontent.com/hillab-dev/hillab/main/... "
        f"for an image: {found}"
    )
