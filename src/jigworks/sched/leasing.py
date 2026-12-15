"""Interactive leases through the daemon (``jigworks lab lease``, the MCP server): start, heartbeat, end, and the sweeper that ends stale ones.

Functions of the daemon (``dm``), split from ``daemon.py`` (decision 0020, section 6)."""

from __future__ import annotations

import logging
import traceback
from typing import TYPE_CHECKING, Any

from jigworks.sched.operator import OperatorError

if TYPE_CHECKING:
    from jigworks.sched.daemon import Daemon

log = logging.getLogger("jigworks.daemon")


def start(
    dm: Daemon,
    selector: str,
    *,
    by: str,
    seconds: float,
    labs: list[str] | None = None,
    principal: Any = None,
) -> dict[str, Any]:
    """Lease a station to a person (``jigworks lab lease``) for up to ``seconds``."""
    from jigworks.sched.operator import take

    assert dm.stations is not None and dm.inventory is not None
    assert dm.index is not None
    taken = take(dm.stations, dm.inventory, selector, f"lease:{by}", labs)
    lid = dm.index.grant_lease(f"interactive:{by}", [taken.sid], by, ttl_s=seconds)
    with dm._lock:
        dm._interactive[lid] = taken.sid
    log.info("station %s leased to %s for %.0fs (lease %s)", taken.sid, by, seconds, lid)
    from jigworks import audit
    from jigworks.principal import local

    audit.emit(
        "lease.granted",
        actor=principal or local(by),
        subject=audit.Subject("lease", lid),
        lab=station_lab(dm, taken.sid),
        station=taken.sid,
        seconds=seconds,
        by=by,
    )
    return {
        "lease_id": lid,
        "station": taken.sid,
        "seconds": seconds,
        "inventory": [str(s) for s in dm.inventory.sources],
    }


def leased_station(dm: Daemon, lease_id: str) -> str | None:
    """The station of an interactive lease, or None."""
    with dm._lock:
        return dm._interactive.get(lease_id)


def station_lab(dm: Daemon, station: str) -> str | None:
    """A station's lab (its id may be qualified or not), or None if there's no such station."""
    assert dm.inventory is not None
    try:
        return dm.inventory.get(station).lab
    except KeyError:
        return None


def heartbeat(dm: Daemon, lease_id: str) -> bool:
    assert dm.index is not None
    return lease_id in dm._interactive and dm.index.heartbeat(lease_id)


def end(
    dm: Daemon, lease_id: str, why: str = "ended by the holder", *, principal: Any = None
) -> dict[str, Any]:
    from jigworks.sched.operator import give_back

    assert dm.stations is not None and dm.inventory is not None
    assert dm.index is not None
    with dm._lock:
        sid = dm._interactive.pop(lease_id, None)
    if sid is None:
        raise OperatorError(f"no interactive lease {lease_id}")
    dm.index.end_lease(lease_id)
    state = give_back(
        dm.stations,
        dm.health,
        dm.inventory.get(sid),
        reflash=dm.config.health.reflash_after_job,
        why=why,
    )
    log.info("lease %s on %s ended (%s): %s", lease_id, sid, why, state)
    from jigworks import audit

    audit.emit(
        "lease.released",
        actor=audit.SYSTEM if why.startswith("revoked") else (principal or audit.SYSTEM),
        subject=audit.Subject("lease", lease_id),
        lab=station_lab(dm, sid),
        station=sid,
        why=why,
        state=state,
    )
    return {"lease_id": lease_id, "station": sid, "state": state}


def sweeper(dm: Daemon) -> None:
    assert dm.index is not None
    while not dm.stop_event.wait(dm.lease_sweep_s):
        for lid in dm.index.revoke_stale_leases():
            log.warning("lease %s revoked: no heartbeat or out of time", lid)
            if lid not in dm._interactive:  # a job's: the interactive ones in lease_end
                from jigworks import audit

                audit.emit(
                    "lease.released",
                    actor=audit.SYSTEM,
                    subject=audit.Subject("lease", lid),
                    why="revoked: no heartbeat or out of time",
                )
            if lid in dm._interactive:
                try:
                    end(dm, lid, "revoked: no heartbeat or out of time")
                except Exception:
                    log.error("ending lease %s: %s", lid, traceback.format_exc())
