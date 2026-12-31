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

A docs page's old address, from when the docs were at the root or before the page was renamed, gets
a page that sends the reader to it.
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
# The pages the docs had at the root, before they moved under /docs/.
AT_ROOT = [
    "api",
    "audit-log",
    "bench-guide",
    "changelog",
    "ci-submit",
    "commands",
    "concept-mapping",
    "concepts",
    "config-format",
    "dashboard",
    "deploying",
    "developing",
    "esp-idf",
    "extending",
    "flaky-tests",
    "glossary",
    "history",
    "identity",
    "install",
    "inventory-format",
    "labs",
    "linux-boards",
    "macos",
    "mcp",
    "name",
    "operating",
    "plan-format",
    "platforms",
    "quickstart",
    "record-format",
    "remote-access",
    "remote-agent",
    "secrets",
    "security",
    "simulation",
    "storage",
    "writing-build-systems",
    "writing-drivers",
    "writing-plugins",
    "writing-providers",
    "writing-runners",
    "writing-tests",
    "zephyr",
]
# Docs pages that moved within /docs/: the old name, and the new one. The build fails for an old
# address whose page is gone until it's listed here.
MOVED = {"mcp": "ai-tools"}
# GitHub Pages can't answer with a 301. Search engines read an immediate refresh as one; the
# script, which goes first, keeps the query and the anchor.
REDIRECT = """<!DOCTYPE html>
<html lang="en">
<meta charset="utf-8">
<title>This page moved</title>
<link rel="canonical" href="{url}">
<script>location.replace("{path}" + location.search + location.hash)</script>
<meta http-equiv="refresh" content="0; url={path}">
<p>This page moved to <a href="{path}">{url}</a>.</p>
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


def redirect(out: Path) -> None:
    """A page at each old address of a docs page, sending the reader to where it is now."""
    old_addresses = [(old, old) for old in AT_ROOT] + [(f"docs/{old}", old) for old in MOVED]
    for address, name in old_addresses:
        new = MOVED.get(name, name)
        if not (out / "docs" / new / "index.html").is_file():
            sys.exit(f"/{address}/ redirects to docs/{new}/, which isn't built: add it to MOVED")
        folder = out / address
        folder.mkdir(parents=True, exist_ok=True)
        page = REDIRECT.format(path=f"/docs/{new}/", url=f"{HOME}docs/{new}/")
        (folder / "index.html").write_text(page, encoding="utf-8")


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
    redirect(out)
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
