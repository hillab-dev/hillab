"""The audit log as a plug-in (decision 0020): its sink, its tables, its part of the daemon."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class AuditPlugin:
    name = "audit"

    def configured(self, config: Any) -> bool:
        return bool(config.audit.enabled)

    def audit_sink(self, home: Any, config: Any) -> Any:
        from jigworks.service.audit.sink import open_sink

        return open_sink(home, config)

    def start(self, daemon: Any) -> None:
        from jigworks.service.audit.store import daemon_started

        daemon_started(daemon)  # the chain's tail checked, old months pruned, audit.started

    def status(self, daemon: Any) -> dict[str, Any]:
        from jigworks.service.audit.sink import status

        return {"audit": status(daemon.home)}

    def readiness(self, daemon: Any) -> list[str]:
        from jigworks.service.audit.health import audit_ok

        return [] if audit_ok(daemon) else ["audit"]

    def routers(self, daemon: Any, need: Any, *, tcp: bool) -> list[Any]:
        from jigworks.service.audit.routes import router

        return [router(daemon, need, tcp=tcp)]

    def commands(self, app: Any) -> None:
        from jigworks.service.audit.cli import audit_app

        app.add_typer(audit_app, name="audit")

    def metadata(self) -> list[Any]:
        from jigworks.service.audit.store import metadata

        return [metadata]

    def rebuild_index(self, index: Any, results_root: Path, dirs: dict[str, Any]) -> None:
        """The audit tables are always cleared (rows of another home's log mustn't survive),
        then refilled from the log's files if there are any."""
        import logging

        from jigworks.service.audit.store import store_for

        audit = Path(dirs.get("audit") or results_root.parent / "audit")
        store = store_for(index.engine, audit)
        store.clear()
        if audit.is_dir():
            for p in store.refill():
                logging.getLogger("jigworks.records.index").warning("audit log: %s", p)


plugin = AuditPlugin()
