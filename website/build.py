"""Assemble hillab.run: the landing page from website/ at the root, the docs under /docs/.

Run it after MkDocs, which writes the docs to site/docs/ (mkdocs.yml's site_dir), and Pagefind, which
indexes them for the docs' search (pagefind.yml):

    uv run --only-group docs mkdocs build --strict
    uv run --only-group docs python -m pagefind
    python website/build.py
    python -m http.server -d site     # then open http://localhost:8000/

The landing page uses the design system straight from design/ (tokens, fonts, logo, status
glyphs), copied under assets/design/ the same way the docs hook serves them to the docs, so the
site keeps no copy of them in git.

llms.txt, the index of the docs' Markdown copies, goes at the root too, with each page's description.
So does sitemap.xml, the landing page and the docs in one, which robots.txt names.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website"
DESIGN = ROOT / "design"
PAGES = ("index.html", "404.html", "site.css", "site.js", "CNAME", "robots.txt")
HOME = "https://hillab.run/"
# A page in the docs' llms.txt, and the description at the top of its source.
LISTED = re.compile(r"^- \[.+\]\(\S+/docs/(?:(\S+)/)?index\.md\)$", re.M)
DESCRIPTION = re.compile(r"\A---\ndescription: (.+)\n")
# Docs pages that moved: the old path under /docs/, and the new one. The old address redirects.
MOVED = {"mcp": "ai-tools"}
REDIRECT = """<!DOCTYPE html>
<html lang="en">
<meta charset="utf-8">
<title>This page moved</title>
<link rel="canonical" href="{url}">
<meta name="robots" content="noindex">
<script>location.replace("../{new}/" + location.hash)</script>
<meta http-equiv="refresh" content="0; url=../{new}/">
<p>This page moved to <a href="../{new}/">{url}</a>.</p>
</html>
"""
# The released version the landing page names: the newest numbered section of the changelog.
RELEASE = re.compile(r"^## (\d+\.\d+\.\d+)\b", re.M)


def described(index: str) -> str:
    """The docs' llms.txt with each page's description after its link."""

    def line(m: re.Match[str]) -> str:
        source = ROOT / "docs" / f"{m[1] or 'index'}.md"
        found = DESCRIPTION.match(source.read_text(encoding="utf-8"))
        if not found:
            sys.exit(f"{source.relative_to(ROOT)} doesn't start with a description")
        return f"{m[0]}: {found[1]}"

    return LISTED.sub(line, index)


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
    for old, new in MOVED.items():
        folder = out / "docs" / old
        folder.mkdir(exist_ok=True)
        page = REDIRECT.format(new=new, url=f"{HOME}docs/{new}/")
        (folder / "index.html").write_text(page, encoding="utf-8")
    # at the root, where assistants look for it, and beside the docs
    index = described((out / "docs" / "llms.txt").read_text(encoding="utf-8"))
    for folder in (out, out / "docs"):
        (folder / "llms.txt").write_text(index, encoding="utf-8")
    # the whole site's: the landing page, then the docs' pages from the sitemap MkDocs wrote
    pages = (out / "docs" / "sitemap.xml").read_text(encoding="utf-8")
    first = f"<url>\n         <loc>{HOME}</loc>\n    </url>\n    <url>"
    (out / "sitemap.xml").write_text(pages.replace("<url>", first, 1), encoding="utf-8")
    shutil.copytree(WEBSITE / "media", out / "media", dirs_exist_ok=True)
    assets = out / "assets" / "design"
    for sub in ("fonts", "logo", "icons"):
        shutil.copytree(DESIGN / sub, assets / sub, dirs_exist_ok=True)
    shutil.copy2(DESIGN / "tokens.css", assets / "tokens.css")


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "site")
