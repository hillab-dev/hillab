"""Interactive leases through the daemon (``hillab lab lease``, the MCP server): start, heartbeat, end, and the sweeper that ends stale ones.

Functions of the daemon (``dm``), split from ``daemon.py`` (decision 0020, section 6)."""

from __future__ import annotations

import logging
import traceback
from typing import TYPE_CHECKING, Any

from hillab.sched.operator import OperatorError

if TYPE_CHECKING:
    from hillab.sched.daemon import Daemon

log = logging.getLogger("hillab.daemon")


def start(
    dm: Daemon,
    selector: str,
    *,
    by: str,
    seconds: float,
    via_proxy: bool = False,
    labs: list[str] | None = None,
    principal: Any = None,
) -> dict[str, Any]:
    """Lease a station to a person (``hillab lab lease``) for up to ``seconds``.

    ``via_proxy``: the holder drives it only through the station proxy, from any machine
    (decision 0022): the canary runs at the end only if the lease flashed, and the lease ends
    after ``leases.idle`` unused."""
    from hillab.principal import local
    from hillab.sched.operator import give_back, take

    assert dm.stations is not None and dm.inventory is not None
    assert dm.index is not None
    taken = take(dm.stations, dm.inventory, selector, f"lease:{by}", labs)
    if via_proxy and taken.station.agent is None:
        give_back(dm.stations, dm.health, taken.station, reflash=False, why="refused")
        raise OperatorError(
            f"station {taken.sid} is served by the coordinator itself, not an agent: lease it "
            "on the coordinator's host (`hillab lab lease` there, without --url)"
        )
    lid = dm.state.grant_lease(f"interactive:{by}", [taken.sid], by, ttl_s=seconds)
    with dm._lock:
        dm._interactive[lid] = taken.sid
    # the holder's token on the station proxy, for this station until the lease ends (0022)
    token = dm.lease_grants.grant(lid, {taken.sid: taken.station}, ttl_s=seconds)
    grant = dm.lease_grants.get(lid)
    if grant is not None:
        grant.via_proxy = via_proxy
        grant.actor = principal or local(by)
    log.info("station %s leased to %s for %.0fs (lease %s)", taken.sid, by, seconds, lid)
    from hillab import audit

    audit.emit(
        "lease.granted",
        actor=principal or local(by),
        subject=audit.Subject("lease", lid),
        lab=station_lab(dm, taken.sid),
        station=taken.sid,
        seconds=seconds,
        by=by,
        via_proxy=via_proxy,
    )
    from hillab.remote.protocol import consoles_apart

    return {
        "lease_id": lid,
        "station": taken.sid,
        "seconds": seconds,
        "inventory": [str(s) for s in dm.inventory.sources],
        "token": token,
        # where the holder drives it from, and what it is (roles, drivers by name)
        "proxy": f"/leases/{lid}/stations/{taken.sid.replace('/', '~')}",
        "station_config": (config := _station_view(taken.station)),
        # its named consoles, apart from it for a holder of an earlier release
        "consoles": consoles_apart(config),
        # False: the coordinator serves it itself, and only its own host can drive it
        "agent": taken.station.agent is not None,
    }


def _station_view(st: Any) -> dict[str, Any]:
    """The station as a lease's holder sees it: devices and instruments with their drivers'
    names, no driver settings (a plug's password, a probe's serial stay on the coordinator)."""
    from hillab.remote.agent import station_json
    from hillab.station.drivers.slots import DEVICE_SLOTS

    d = station_json(st)
    for dev in d.get("devices", []):
        for slot in DEVICE_SLOTS:
            if isinstance(dev.get(slot), dict):
                dev[slot] = {"driver": dev[slot].get("driver")}
        if dev.get("consoles"):
            dev["consoles"] = {
                name: {"driver": c.get("driver"), "default": c.get("default", False)}
                for name, c in dev["consoles"].items()
            }
    d["instruments"] = [
        {k: v for k, v in i.items() if k in ("id", "kind", "driver", "wired_to")}
        for i in d.get("instruments", [])
    ]
    d.pop("agent", None)
    return d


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
    return lease_id in dm._interactive and dm.state.heartbeat(lease_id)


def end(
    dm: Daemon, lease_id: str, why: str = "ended by the holder", *, principal: Any = None
) -> dict[str, Any]:
    from hillab.sched.operator import give_back

    assert dm.stations is not None and dm.inventory is not None
    assert dm.index is not None
    with dm._lock:
        sid = dm._interactive.pop(lease_id, None)
    if sid is None:
        raise OperatorError(f"no interactive lease {lease_id}")
    dm.state.end_lease(lease_id)
    # its token stops working, its streams close, and agent leases it opened end, so the
    # teardown and canary below find the station free (decision 0022)
    grant = dm.lease_grants.revoke(lease_id)
    if grant is not None:
        from hillab.remote.proxy import end_agent_leases

        end_agent_leases(grant)
    # the canary: after any lease its holder could drive directly; after one driven only
    # through the proxy, only if it flashed or forwarded (decision 0022, section 2)
    reflash = dm.config.health.reflash_after_job and (
        grant is None or not grant.via_proxy or grant.changed
    )
    state = give_back(dm.stations, dm.health, dm.inventory.get(sid), reflash=reflash, why=why)
    log.info("lease %s on %s ended (%s): %s", lease_id, sid, why, state)
    from hillab import audit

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


def idle_leases(dm: Daemon) -> list[str]:
    """Leases driven through the proxy that have gone unused for ``leases.idle``."""
    from hillab.util.timefmt import parse_duration

    if dm.config.leases.idle is None:
        return []
    limit = parse_duration(dm.config.leases.idle)
    with dm._lock:
        held = list(dm._interactive)
    out = []
    for lid in held:
        g = dm.lease_grants.get(lid)
        if g is not None and g.via_proxy and g.idle_s() > limit:
            out.append(lid)
    return out


def keeper(dm: Daemon) -> None:
    """Keep interactive leases' agent leases alive between their holders' commands."""
    from hillab.remote import protocol
    from hillab.remote.proxy import keep_alive

    while not dm.stop_event.wait(protocol.HEARTBEAT_S / 2):
        try:
            keep_alive(dm.lease_grants)
        except Exception:
            log.error("keeping agent leases: %s", traceback.format_exc())


def sweeper(dm: Daemon) -> None:
    assert dm.index is not None
    while not dm.stop_event.wait(dm.lease_sweep_s):
        try:
            idle = idle_leases(dm)
        except Exception:  # never stop sweeping stale leases over it
            log.error("finding idle leases: %s", traceback.format_exc())
            idle = []
        for lid in idle:
            log.warning("lease %s ended: idle for %s", lid, dm.config.leases.idle)
            try:
                end(dm, lid, f"revoked: idle for {dm.config.leases.idle}")
            except Exception:
                log.error("ending lease %s: %s", lid, traceback.format_exc())
        for lid in dm.state.revoke_stale_leases():
            log.warning("lease %s revoked: no heartbeat or out of time", lid)
            if lid not in dm._interactive:  # a job's: the interactive ones in lease_end
                from hillab import audit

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
