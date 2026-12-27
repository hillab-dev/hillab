"""The widths of our fonts' characters, for render.mjs: Pele sizes a box from its label's width.

    uv run --with fonttools --with brotli python scripts/diagrams/widths.py

Rewrites widths.json. Run it only when design/fonts/ changes.
"""

from __future__ import annotations

import json
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

HERE = Path(__file__).resolve().parent
FONTS = HERE.parents[1] / "design" / "fonts"
# As docs/stylesheets/hillab.css draws them.
FACES = {
    "text": ("atkinson-hyperlegible-next-latin.woff2", {"wght": 400}),
    "display": ("archivo-latin.woff2", {"wght": 800, "wdth": 118}),
    "mono": ("atkinson-hyperlegible-mono-latin.woff2", {"wght": 400}),
}


def widths(name: str, axes: dict[str, float]) -> dict[str, float]:
    """Each printable character's advance width, in ems."""
    font = instantiateVariableFont(TTFont(FONTS / name), axes)
    em, names, metrics = font["head"].unitsPerEm, font.getBestCmap(), font["hmtx"]
    return {
        chr(c): round(metrics[g][0] / em, 4)
        for c, g in sorted(names.items())
        if 0x20 <= c < 0x100 or c in (0x2019, 0x2026)
    }


if __name__ == "__main__":
    table = {face: widths(*spec) for face, spec in FACES.items()}
    text = json.dumps(table, ensure_ascii=True, indent=1) + "\n"
    (HERE / "widths.json").write_text(text, encoding="utf-8")
