"""MkDocs hook: serve the design system from design/, so the docs never keep a copy of it.

design/tokens.css, its fonts and the logo files are added to the site under assets/design/, and
each status glyph in design/icons/status.svg becomes a CSS variable (``--g-passed`` ...) holding
it as a standalone SVG, for use as a mask. DESIGN.md says what they mean.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

from mkdocs.config.defaults import MkDocsConfig
from mkdocs.structure.files import File, Files

DESIGN = Path(__file__).resolve().parents[2] / "design"
PREFIX = "assets/design"
SYMBOL = re.compile(r'<symbol id="(g-[a-z]+)" viewBox="([^"]+)">(.*?)</symbol>', re.S)


def glyphs_css(sprite: str) -> str:
    """One custom property per glyph: the symbol as a data-URI SVG, ink black (masks ignore colour)."""
    lines = [
        "/* Generated from design/icons/status.svg by docs/hooks/design_assets.py. */",
        ":root {",
    ]
    for gid, box, body in SYMBOL.findall(sprite):
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}" color="#000">'
            + body.strip()
            + "</svg>"
        )
        lines.append(f'  --{gid}: url("data:image/svg+xml,{quote(svg, safe=" =:/")}");')
    lines.append("}")
    return "\n".join(lines) + "\n"


def on_files(files: Files, config: MkDocsConfig) -> Files:
    sources = [DESIGN / "tokens.css", *sorted((DESIGN / "fonts").glob("*.woff2"))]
    sources += [
        p for p in sorted((DESIGN / "logo").iterdir()) if p.suffix in {".svg", ".png", ".ico"}
    ]
    for src in sources:
        # Registered under the path it is served at, so pages can link to it (the logo).
        uri = f"{PREFIX}/{src.relative_to(DESIGN).as_posix()}"
        files.append(File.generated(config, uri, abs_src_path=str(src)))
    sprite = (DESIGN / "icons" / "status.svg").read_text(encoding="utf-8")
    files.append(File.generated(config, f"{PREFIX}/glyphs.css", content=glyphs_css(sprite)))
    return files
