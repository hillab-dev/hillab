"""The static report's stylesheet on a phone: wide tables scroll inside their card, with an
edge where columns are hidden, and nothing makes the page itself wider than the screen."""

from __future__ import annotations

import re
from pathlib import Path

CSS = (
    Path(__file__).resolve().parents[2] / "src" / "hillab" / "report" / "assets" / "report.css"
).read_text(encoding="utf-8")


def rules(selector: str) -> str:
    """Every declaration block for exactly ``selector``, joined."""
    pattern = re.compile(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", re.M)
    return " ".join(pattern.findall(CSS))


def test_a_card_scrolls_its_table_and_marks_the_hidden_side():
    card = rules(".card")
    assert "overflow-x: auto" in card
    # covers that scroll with the table over an ink edge that stays put, at both sides
    assert card.count("no-repeat local") == 2 and card.count("no-repeat scroll") == 2
    assert "var(--ink)" in card
    # the table must not paint over the card's edges
    assert "background: transparent" in rules(".card > table")
    # a table alone fills its card: nothing past the last column scrolls
    assert "padding: 0" in rules(".card:has(> table:only-child)")


def test_grids_never_ask_for_more_than_the_screen():
    for sel in (".grid2", ".grid2.charts"):
        widths = re.findall(r"minmax\(([^,]+),", rules(sel))
        assert widths and widths[-1].startswith("min("), (sel, widths)


def test_a_cards_figures_line_up():
    """A card of figures (.card.counts) has them side by side: the gap between a card's stacked
    blocks would push every figure but the first down."""
    assert "margin-top: var(--space-sm)" in rules(".card > div + div")
    assert "margin-top: 0" in rules(".card.counts > div")
