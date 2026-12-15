"""Which project a run's station time is charged to (decision 0017, section 1.3): its repo's
policy project, else ``(local)``. Core's, so the queue and the station book can name projects
whether or not fair share (``jigworks.service.fairshare``) is loaded."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jigworks.home import Config

LOCAL = "(local)"  # runs of a local directory: the daemon's own user's


def project_of(config: Config, repo: str | None) -> str:
    """The project a run counts under: its repo's policy project, else ``(local)``."""
    return config.project_of(repo) or LOCAL


def row_project(config: Config, row: dict[str, Any]) -> str:
    """A queue row's project; rows queued before schema 3 have none: from their request."""
    if row.get("project"):
        return row["project"]
    try:
        repo = json.loads(row.get("request") or "{}").get("repo")
    except ValueError:
        repo = None
    return project_of(config, repo)
