"""The HIL Lab versions that the docs, the examples and the compose file name (issue #43).

Each is the newest release in CHANGELOG.md. In a release's commit, once its section is there::

    python scripts/version_pins.py          # move every pin to it
    python scripts/version_pins.py --check  # only list the ones that are behind (a test does this)
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FULL, SHORT = r"\d+\.\d+\.\d+", r"\d+\.\d+"
# what stands before a pinned version: X.Y.Z, then X.Y (the image's tag for a series)
PINS = [
    (re.compile(rf"(\bhillab@)({FULL})\b"), True),
    (re.compile(rf"(\bhillab(?:\[[\w,-]+\])?==)({FULL})\b"), True),
    (re.compile(rf"(\bhillab_version: \")({FULL})\b"), True),
    (re.compile(rf"(\bhillab-dev/hillab:)({SHORT})\b(?!\.)"), False),
    (re.compile(rf"(\bhillab-dev/hillab/v)({FULL})\b"), True),
    (re.compile(rf"(a version, such as :)({SHORT})\b(?!\.)"), False),
]


def newest(root: Path = ROOT) -> str:
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(rf"^## ({FULL})\b", text, flags=re.M)
    if m is None:
        raise SystemExit("CHANGELOG.md has no release")
    return m.group(1)


def files(root: Path = ROOT) -> list[Path]:
    out = [root / "README.md", root / "CONTRIBUTING.md"]
    for top in ("docs", "deploy", "examples", "website"):
        out += [p for p in sorted((root / top).rglob("*")) if p.suffix in SUFFIXES]
    skip = (root / "docs" / "_plans", root / "docs" / "changelog.md")
    return [p for p in out if p.is_file() and not any(p.is_relative_to(s) for s in skip)]


SUFFIXES = {".md", ".yaml", ".yml", ".html", ".toml", ".example"}


def moved(text: str, version: str) -> str:
    """``text`` with every pin at ``version``."""
    for pattern, full in PINS:
        v = version if full else version.rpartition(".")[0]
        text = pattern.sub(lambda m, v=v: m.group(1) + v, text)
    return text


def stale(root: Path = ROOT) -> list[str]:
    version, out = newest(root), []
    for p in files(root):
        text = p.read_text(encoding="utf-8")
        new = moved(text, version).splitlines()
        for n, (was, now) in enumerate(zip(text.splitlines(), new, strict=True), 1):
            if was != now:
                out.append(f"{p.relative_to(root)}:{n}: {was.strip()}")
    return out


def main() -> int:
    behind = stale()
    if "--check" in sys.argv[1:]:
        print("\n".join(behind) or f"every pin is at {newest()}")
        return 1 if behind else 0
    for p in files():
        text = p.read_text(encoding="utf-8")
        if (new := moved(text, newest())) != text:
            p.write_text(new, encoding="utf-8")
    print("\n".join(f"moved to {newest()}: {line}" for line in behind) or "nothing to move")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
