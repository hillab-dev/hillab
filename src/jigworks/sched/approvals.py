"""Per-commit approvals of untrusted runs (decision D17), and what is decided about a PR head
before it runs. Core's: ``jigworks approve`` and the poller use them; the forge plug-in checks
PR authors and reads ``/jigworks approve`` comments."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jigworks.util.fs import atomic_write_text
from jigworks.util.timefmt import iso
from jigworks.util.urls import norm_url


class ApprovalStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict[str, dict[str, dict[str, Any]]]:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text())

    def get(self, repo: str, sha: str) -> dict[str, Any] | None:
        return self.load().get(norm_url(repo), {}).get(sha)

    def add(
        self, repo: str, sha: str, *, by: str, via: str, pr: int | None, by_id: str | None = None
    ) -> dict[str, Any]:
        """``by_id``: the approver's stable id (decision 0016), so a rename can't hide who."""
        data = self.load()
        entry: dict[str, Any] = {"by": by, "at": iso(), "via": via}
        if by_id:
            entry["by_id"] = by_id
        if pr is not None:
            entry["pr"] = pr
        data.setdefault(norm_url(repo), {})[sha] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.path, json.dumps(data, indent=2, sort_keys=True) + "\n")
        return entry


@dataclass
class PrDecision:
    run: bool
    trust: str = "untrusted"
    author: str | None = None
    base_ref: str | None = None
    why: str = ""
