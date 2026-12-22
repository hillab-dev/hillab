"""Assemble hillab.run: the landing page from website/ at the root, the docs under /docs/.

Run it after MkDocs, which writes the docs to site/docs/ (mkdocs.yml's site_dir):

    uv run --group docs mkdocs build --strict
    python website/build.py
    python -m http.server -d site     # then open http://localhost:8000/

The landing page uses the design system straight from design/ (tokens, fonts, logo, status
glyphs), copied under assets/design/ the same way the docs hook serves them to the docs, so the
site keeps no copy of them in git.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website"
DESIGN = ROOT / "design"
PAGES = ("index.html", "404.html", "site.css", "site.js", "CNAME")
# The released version the landing page names: the newest numbered section of the changelog.
RELEASE = re.compile(r"^## (\d+\.\d+\.\d+)\b", re.M)


def build(out: Path) -> None:
    if not (out / "docs" / "index.html").is_file():
        sys.exit(f"{out}/docs/ has no index.html: run `mkdocs build` first")
    match = RELEASE.search((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    if not match:
        sys.exit("CHANGELOG.md has no released version (a heading like '## 1.2.3')")
    for name in PAGES:
        if name.endswith(".html"):
            page = (WEBSITE / name).read_text(encoding="utf-8")
            (out / name).write_text(page.replace("{{ version }}", match[1]), encoding="utf-8")
        else:
            shutil.copy2(WEBSITE / name, out / name)
    shutil.copytree(WEBSITE / "media", out / "media", dirs_exist_ok=True)
    assets = out / "assets" / "design"
    for sub in ("fonts", "logo", "icons"):
        shutil.copytree(DESIGN / sub, assets / sub, dirs_exist_ok=True)
    shutil.copy2(DESIGN / "tokens.css", assets / "tokens.css")


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "site")
