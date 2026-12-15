"""The mirror plug-in (decision 0020): active when ``config.yaml`` has ``store.mirror``."""

from __future__ import annotations

from typing import Any


class MirrorPlugin:
    name = "mirror"

    def configured(self, config: Any) -> bool:
        return config.store.mirror is not None

    def start(self, daemon: Any) -> None:
        """Made at start, started once the start has redacted what a stopped daemon left."""
        from jigworks.service.store.mirror import S3Mirror

        daemon.store_mirror = S3Mirror(daemon.home, daemon.config.store.mirror)

    def ready(self, daemon: Any) -> None:
        mirror = getattr(daemon, "store_mirror", None)
        if mirror is not None:
            mirror.start()  # its first sweep at once

    def stop(self, daemon: Any) -> None:
        mirror = getattr(daemon, "store_mirror", None)
        if mirror is not None:
            mirror.stop()  # an upload in flight finishes
            daemon.store_mirror = None

    def mirror_status(self, home: Any, config: Any, daemon: Any) -> dict[str, Any]:
        mirror = getattr(daemon, "store_mirror", None) if daemon is not None else None
        if mirror is not None:
            return mirror.status()
        from jigworks.service.store.mirror import pending_runs

        return {
            "configured": True,
            "url": config.store.mirror.url,
            "running": False,
            "runs_pending": len(pending_runs(home.results)),
            "last_success": None,
            "last_error": None,
        }

    def commands(self, app: Any) -> None:
        from jigworks.service.store.cli import pull

        for group in app.registered_groups:
            if group.name == "store" and group.typer_instance is not None:
                group.typer_instance.command("pull")(pull)


plugin = MirrorPlugin()
