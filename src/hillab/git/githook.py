"""A ``post-receive`` hook for a bare repo: each pushed branch or tag becomes ``hillab enqueue``."""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

TEMPLATE = """#!/bin/sh
# Installed by `hillab githook`. Enqueues a HIL Lab run for every pushed branch or tag.
HILLAB={hillab}
HOME_OPT={home_opt}
REPO="$(cd "$(dirname "$0")/.." && pwd)"
while read old new ref; do
  [ "$new" = "0000000000000000000000000000000000000000" ] && continue
  case "$ref" in
    refs/heads/*) event=push ;;
    refs/tags/*) event=tag ;;
    *) continue ;;
  esac
  "$HILLAB" enqueue $HOME_OPT --event "$event" --priority pr "$REPO" "$new" >/dev/null 2>&1 \\
    || echo "hillab: could not enqueue $ref (is the daemon running?)" >&2
done
"""


def render(home: Path | None = None) -> str:
    hillab = Path(sys.argv[0]).resolve() if Path(sys.argv[0]).name == "hillab" else Path("hillab")
    home_opt = f"--home {shlex.quote(str(home))}" if home else ""
    return TEMPLATE.format(hillab=shlex.quote(str(hillab)), home_opt=shlex.quote(home_opt))


def install(bare_repo: Path, home: Path | None = None) -> Path:
    hooks = bare_repo / "hooks" if (bare_repo / "hooks").exists() else bare_repo / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    path = hooks / "post-receive"
    path.write_text(render(home), encoding="utf-8")
    path.chmod(0o755)
    return path
