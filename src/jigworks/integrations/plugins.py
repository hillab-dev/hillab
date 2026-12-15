"""Jigworks's own integrations as plug-ins (decision 0020).

* ``publish``: forge statuses, the PR comment and chat rooms, for a configured repo with a
  ``forge:`` or when ``notify:`` names rooms.
* ``gitnotes``: a run summary on ``refs/notes/jigworks``, with ``adapters: {git_notes: true}``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


class PublishPlugin:
    name = "publish"

    def configured(self, config: Any) -> bool:
        return bool(config.notify) or any(r.forge is not None for r in config.repos)

    def publisher(self, home: Any, config: Any, http: Any) -> Any:
        from jigworks.integrations.publish import Publisher

        return Publisher(home, config, http)


class GitNotesPlugin:
    name = "gitnotes"

    def configured(self, config: Any) -> bool:
        return bool(config.adapters.git_notes)

    def after_run(self, config: Any, root: Path, run: Any) -> None:
        from jigworks.integrations.gitnotes import publish

        publish(root, run)


publish = PublishPlugin()
gitnotes = GitNotesPlugin()
