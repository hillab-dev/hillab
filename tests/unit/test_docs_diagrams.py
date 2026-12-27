"""The docs' diagrams: each is drawn, used and described (scripts/diagrams/render.mjs)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

DOCS = Path(__file__).resolve().parents[2] / "docs"
NAMES = sorted({p.stem.removesuffix("-narrow") for p in (DOCS / "diagrams").glob("*.mmd")})


@pytest.mark.parametrize("name", NAMES)
def test_diagram_is_drawn_for_the_column_and_the_phone(name: str) -> None:
    drawn = (DOCS / "diagrams" / f"{name}.html").read_text(encoding="utf-8")
    assert "d-narrow" in drawn
    assert "d-wide" in drawn
    assert drawn.count("<desc ") == drawn.count('role="img"') == drawn.count("data-diagram=")


def test_every_diagram_is_on_a_page() -> None:
    pages = "".join(p.read_text(encoding="utf-8") for p in DOCS.glob("*.md"))
    used = set(re.findall(r'--8<-- "docs/diagrams/([a-z-]+)\.html"', pages))
    assert used == set(NAMES)


def test_no_page_draws_with_characters() -> None:
    for page in DOCS.glob("*.md"):
        found = re.search("[├└│┌┐]|──", page.read_text(encoding="utf-8"))
        assert not found, f"{page.name}: draw it in docs/diagrams/ instead"
