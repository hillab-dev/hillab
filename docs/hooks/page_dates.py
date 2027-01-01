"""MkDocs hook: date each page in the sitemap by its last commit, not by the day of the build.

A page that includes another file (README.md, CHANGELOG.md, CONTRIBUTING.md) takes the later of the
two dates. Where there's no history to read (no git, or a shallow clone, in which every file looks
changed by the last commit), or for a page not committed yet, the sitemap leaves the date out: a
wrong one is worse than none.
"""

from __future__ import annotations

import re
import subprocess
from functools import cache
from pathlib import Path

from mkdocs.config.defaults import MkDocsConfig
from mkdocs.structure.files import Files
from mkdocs.structure.pages import Page

# `--8<-- "README.md:intro"`: the file, without the section.
INCLUDE = re.compile(r'^--8<-- "([^":]+)', re.M)
# Pages without a date, with the build day MkDocs gave them.
undated: list[tuple[Page, str]] = []


def git(root: Path, *args: str) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return ""
    return done.stdout.strip()


@cache
def has_history(root: Path) -> bool:
    return git(root, "rev-parse", "--is-shallow-repository") == "false"


def last_changed(root: Path, paths: list[Path]) -> str | None:
    """The day of the newest commit to any of the files, as YYYY-MM-DD."""
    if not has_history(root):
        return None
    return git(root, "log", "-1", "--format=%cs", "--", *map(str, paths)) or None


def on_page_markdown(markdown: str, page: Page, config: MkDocsConfig, files: Files) -> None:
    root = Path(config.config_file_path).parent
    if page.file.abs_src_path is None:
        return
    paths = [Path(page.file.abs_src_path), *(root / name for name in INCLUDE.findall(markdown))]
    changed = last_changed(root, paths)
    if changed is None:
        undated.append((page, page.update_date))
    # None leaves <lastmod> out, though MkDocs types the date as a string.
    page.update_date = changed  # pyright: ignore[reportAttributeAccessIssue]


def on_post_template(output: str, template_name: str, config: MkDocsConfig) -> None:
    """Once the sitemap is rendered, give the undated pages their build day back: MkDocs compares
    every page's date to stamp sitemap.xml.gz, and fails on a None."""
    if template_name == "sitemap.xml":
        for page, built in undated:
            page.update_date = built
        undated.clear()
