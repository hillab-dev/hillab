"""What a caller sees (decisions 0014 and 0016): its labs' stations, leases and agents; its
projects' runs whole, and of other runs the jobs that ran on its labs' stations. Shared by
``create_app`` and the routers."""

from __future__ import annotations

from typing import Any

from jigworks.principal import Principal
from jigworks.service.auth import policy


def project_of(daemon: Any, run: dict[str, Any]) -> str | None:
    """A run's policy project (from its repo, never the plan's name); None: a local
    directory's."""
    return daemon.config.project_of(run.get("repo"))


def lab_of(daemon: Any, sid: str | None) -> str | None:
    """A station's lab: the part before ``/``, else the daemon's view of it."""
    return sid.split("/", 1)[0] if sid and "/" in sid else daemon.station_lab(sid or "")


def sees_station(daemon: Any, principal: Principal, sid: str | None) -> bool:
    lab = lab_of(daemon, sid)
    return lab is not None and policy.may(principal, "read", lab=lab, config=daemon.config)


def sees_job_on_station(daemon: Any, principal: Principal, sid: str | None) -> bool:
    """A restricted lab token's (or a lab-admin's) way into another project's run: a job on
    its stations."""
    return policy.lab_jobs(principal, lab_of(daemon, sid))
