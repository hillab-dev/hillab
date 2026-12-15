"""Workers as a plug-in (decision 0020): attempts on other machines, through the coordinator's
station proxy (``proxy.py``, with ``grants.py``'s attempt tokens), and the worker side of
``jigworks agent`` (``--builds``, ``--runs``, ``--sandbox``: ``jobs.py``, ``sandbox.py``).

Counted as configured whenever it is installed: workers register themselves, and no config
section switches them on (``workers:`` is the daemon's own concurrency).
"""

from __future__ import annotations

from typing import Any


class WorkersPlugin:
    name = "workers"

    def configured(self, config: Any) -> bool:
        return True

    def daemon_init(self, daemon: Any) -> None:
        from jigworks.service.workers.grants import Grants

        daemon.grants = Grants()

    def routers(self, daemon: Any, need: Any, *, tcp: bool) -> list[Any]:
        from fastapi import APIRouter

        from jigworks.service.workers.proxy import add_station_proxy

        r = APIRouter()
        add_station_proxy(r, lambda: getattr(daemon, "grants", None))
        return [r]

    def worker_sandbox(self, kind: str, config: Any, root: Any) -> Any:
        """The sandbox ``jigworks agent --sandbox`` runs untrusted attempts in, checked;
        ValueError if it can't run here."""
        from jigworks.service.workers.sandbox import Sandbox, SandboxError

        try:
            sb = Sandbox(kind, config, root)
            sb.check()
        except SandboxError as e:
            raise ValueError(str(e)) from e
        return sb

    def worker_jobs(self, home: Any, offers: Any, artifact_path: Any, **kw: Any) -> Any:
        """The jobs ``jigworks agent --builds/--runs`` takes from its coordinator."""
        from jigworks.service.workers.jobs import AgentJobs

        return AgentJobs(home, offers, artifact_path, **kw)


plugin = WorkersPlugin()
