"""Backup and restore as a plug-in (decision 0020): commands only, so always active."""

from __future__ import annotations

from typing import Any


class OpsPlugin:
    name = "ops"

    def configured(self, config: Any) -> bool:
        return True

    def commands(self, app: Any) -> None:
        from jigworks.service.ops.cli import backup, restore

        app.command("backup")(backup)
        app.command("restore")(restore)


plugin = OpsPlugin()
