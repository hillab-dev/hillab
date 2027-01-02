"""Held leases (decision 0022, section 2): ``hillab lab lease`` records the lease it holds, so
``hillab lab console|power|flash|reset|forward`` in another terminal can use it.

One file per lease in ``$XDG_STATE_HOME/hillab/leases/`` (``~/.local/state`` by default),
readable by the user only: it holds the lease's token. The holder removes it when the lease
ends; a file whose holder has gone (its process ended) is ignored and removed.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any

from hillab.station.inventory import AgentRef, Station
from hillab.util import hostos


def directory() -> Path:
    return hostos.user_dir("state") / "leases"


def _file(lease_id: str) -> Path:
    return directory() / f"{lease_id}.json"


def record(held: dict[str, Any]) -> Path:
    """Write ``held`` (lease_id, station, coordinator, token, proxy, station_config, ...),
    readable by the user only."""
    d = directory()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = _file(held["lease_id"])
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({**held, "pid": os.getpid()}, f)
    tmp.replace(path)
    return path


def forget(lease_id: str) -> None:
    with contextlib.suppress(OSError):
        _file(lease_id).unlink()


def _alive(pid: Any) -> bool:
    return isinstance(pid, int) and hostos.pid_alive(pid)


def held() -> list[dict[str, Any]]:
    """The leases held on this machine whose holder still runs."""
    out = []
    d = directory()
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.json")):
        try:
            got = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not _alive(got.get("pid")):
            with contextlib.suppress(OSError):
                p.unlink()
            continue
        out.append(got)
    return out


def find(station: str, coordinator: str | None = None) -> dict[str, Any] | None:
    """The held lease on ``station`` (its id, qualified or not), on ``coordinator`` if given."""
    for h in held():
        sid = h.get("station", "")
        if station not in (sid, sid.split("/", 1)[-1]):
            continue
        if coordinator is not None and h.get("coordinator") != coordinator:
            continue
        return h
    return None


def station(held: dict[str, Any]) -> Station:
    """The held lease's station, reached through the coordinator's proxy with its token."""
    from hillab.remote.client import unix_url
    from hillab.remote.protocol import consoles_back

    coordinator = held["coordinator"]
    if coordinator.startswith("unix:"):
        url = unix_url(coordinator.removeprefix("unix:"), held["proxy"])
    else:
        url = coordinator.rstrip("/") + held["proxy"]
    ref = AgentRef(name="coordinator", url=url, key=held["token"])
    config = consoles_back(held["station_config"], held.get("consoles"))
    return Station.model_validate(config).with_agent(ref)
