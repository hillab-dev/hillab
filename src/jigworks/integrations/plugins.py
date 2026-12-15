"""Jigworks's own integrations as plug-ins (decision 0020).

* ``publish``: forge statuses, the PR comment and chat rooms, for a configured repo with a
  ``forge:`` or when ``notify:`` names rooms.
* ``gitnotes``: a run summary on ``refs/notes/jigworks``, with ``adapters: {git_notes: true}``.
* ``forge``: pull requests and webhooks: who wrote a PR head (its trust), ``/jigworks approve``
  comments, and ``POST /hooks``; active when ``config.yaml`` lists repos.
* ``mcp``: ``jigworks mcp``, the daemon's API as MCP tools (needs the ``mcp`` extra).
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


class ForgePlugin:
    name = "forge"

    def configured(self, config: Any) -> bool:
        return bool(config.repos)  # any repo may send webhooks (a missing secret: told so)

    def decide_pr(self, daemon: Any, repo: Any, trigger: Any) -> Any:
        from jigworks.integrations.pulls import decide

        return decide(daemon, repo, trigger)

    def after_poll(self, daemon: Any, repo: Any) -> None:
        if repo.pull_requests and repo.forge is not None:
            from jigworks.integrations.pulls import scan_approvals

            scan_approvals(daemon, repo)

    def routers(self, daemon: Any, need: Any, *, tcp: bool) -> list[Any]:
        from jigworks.integrations.hooks_routes import router

        return [router(daemon, need, tcp=tcp)]


class McpPlugin:
    name = "mcp"

    def configured(self, config: Any) -> bool:
        return True  # a command only

    def commands(self, app: Any) -> None:
        from jigworks.integrations.mcp_cli import mcp

        app.command("mcp")(mcp)


forge = ForgePlugin()
publish = PublishPlugin()
gitnotes = GitNotesPlugin()
mcp = McpPlugin()
