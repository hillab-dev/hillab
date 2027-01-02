"""The daemon's agents and workers: registration (each name bound to its token's owner), adoption, tunnels, and the watch that marks them gone.

Functions of the daemon (``dm``), split from ``daemon.py`` (decision 0020, section 6)."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from hillab.policy import UNSET
from hillab.remote.registry import AgentState
from hillab.station.inventory import Inventory

if TYPE_CHECKING:
    from hillab.sched.daemon import Daemon

log = logging.getLogger("hillab.daemon")


# ------------------------------------------------------------------ remote agents
def load_files(dm: Daemon) -> None:
    """Stations of agents registered before a restart: usable once they re-register."""
    assert dm.inventory is not None
    for f in sorted(dm.agents_dir.glob("*--*.yaml")):
        try:
            part = Inventory.load(f)
        except Exception as e:
            log.warning("ignoring %s: %s", f, e)
            continue
        for st in part.stations:
            assert st.agent is not None
            a = dm.agents.setdefault(
                st.agent.name, AgentState(st.agent.name, st.agent.url, reconnecting=True)
            )
            a.stations.append(st.qualified_id)
            if f not in a.files:
                a.files.append(f)
        dm.inventory.stations += part.stations
        dm.inventory.sources += part.sources
    from hillab.remote.registry import read_owners

    # which token owns each agent name; applied when the agent (re-)registers
    dm._agent_owners = read_owners(dm.agents_dir)
    for name, a in dm.agents.items():
        own(a, dm._agent_owners.get(name))


def own(a: AgentState, owner: dict[str, Any] | None) -> None:
    if owner is not None:
        a.token_id = owner.get("token")
        a.token_labs = owner.get("labs")
        a.token_projects = owner.get("projects")


def claim_tunnel(dm: Daemon, name: str, token_id: str) -> str | None:
    """Why ``token_id`` may not open agent ``name``'s tunnel, or None (and it's recorded as
    the tunnel's opener): the name belongs to the token that first registered it."""
    with dm._lock:
        owner = owner_token(dm, name)
        if owner not in (None, token_id):
            return f"agent {name} is registered with another token"
        if owner is None and known(dm, name):
            return adopt_hint(name)
        dm._tunnel_openers[name] = token_id
    return None


def end_dead_tunnels(dm: Daemon) -> None:
    """Close each tunnel whose token was revoked or has expired: it was checked only when the
    tunnel opened. Its agent is lost at once, and can't come back with that token."""
    from hillab.api.tokens import TokenRegistry

    with dm._lock:
        openers = {n: t for n, t in dm._tunnel_openers.items() if dm.tunnels.url(n) is not None}
    if not openers:
        return
    try:
        tokens = {f"token:{t.id}": t for t in TokenRegistry(dm.home.tokens).list()}
    except (OSError, ValueError) as e:
        log.warning("can't check the agents' tokens: %s", e)
        return
    for name, token_id in openers.items():
        entry = tokens.get(token_id)
        if entry is not None and not entry.expired():
            continue
        with dm._lock:
            if dm._tunnel_openers.get(name) != token_id:  # opened anew with another token
                continue
            del dm._tunnel_openers[name]
            a = dm.agents.get(name)
            if a is not None and a.tunnel:
                a.last_seen = time.monotonic() - a.silence_limit() - 1
        what = f"token {entry.name!r} expired" if entry is not None else "token was revoked"
        log.warning("agent %s: its %s: closing its tunnel", name, what)
        dm.tunnels.drop(name)


def owner_token(dm: Daemon, name: str) -> str | None:
    a = dm.agents.get(name)
    return a.token_id if a is not None else dm._agent_owners.get(name, {}).get("token")


def known(dm: Daemon, name: str) -> bool:
    """This coordinator has seen the name: a live (or remembered) registration, its stations'
    inventory files, its host profile or its ``.known`` mark (R-S1)."""
    from hillab.remote.registry import known_on_disk

    return name in dm.agents or known_on_disk(dm.agents_dir, name)


def adopt_hint(name: str) -> str:
    return (
        f"agent {name} is known to this coordinator but bound to no token (registered before "
        "agent names had owners, or over the Unix socket): no token may take it over. On "
        f"the coordinator, run `hillab agent adopt {name} --token <its token's name or id>`"
    )


def adopt(dm: Daemon, name: str, token_ref: str, actor: Any = None) -> dict[str, Any]:
    """Bind agent ``name`` to a token (``hillab agent adopt``): its owner record is written
    and only that token may register the name from then on. Audited (required) first."""
    from hillab import audit
    from hillab.api.tokens import TokenRegistry
    from hillab.principal import local
    from hillab.remote.registry import adopt_check, find_token, write_owner_record

    entry = find_token(TokenRegistry(dm.home.tokens).list(), token_ref)
    with dm._lock:
        current = {"token": owner_token(dm, name)}
        owner = adopt_check(name, entry, current)
        audit.emit(
            "agent.adopted",
            actor=actor or local(),
            subject=audit.Subject("agent", name),
            owner=owner["token"],
            token_name=entry.name,
            labs=owner["labs"],
            projects=owner["projects"],
        )
        write_owner_record(dm.agents_dir, name, owner)
        dm._agent_owners[name] = owner
        a = dm.agents.get(name)
        if a is not None:
            own(a, owner)
    return {"agent": name, **owner}


def disown(dm: Daemon, name: str, actor: Any = None) -> dict[str, Any]:
    """Unbind agent ``name`` from its token (``hillab agent disown``): no token may then
    register it until it's adopted again. Audited (required) first."""
    from hillab import audit
    from hillab.principal import local
    from hillab.remote.registry import remove_owner

    with dm._lock:
        held = owner_token(dm, name)
        if held is None:
            raise ValueError(f"agent {name} is bound to no token")
        audit.emit(
            "agent.disowned",
            actor=actor or local(),
            subject=audit.Subject("agent", name),
            owner=held,
        )
        remove_owner(dm.agents_dir, name)
        dm._agent_owners.pop(name, None)
        dm._tunnel_openers.pop(name, None)
        a = dm.agents.get(name)
        if a is not None:
            a.token_id = a.token_labs = a.token_projects = None
    dm.tunnels.drop(name)  # opened with that token, and nothing would check it from now on
    return {"agent": name, "owner": held}


def register(dm: Daemon, body: dict[str, Any], principal: Any = None) -> dict[str, Any]:
    """An agent's registration, repeated every few seconds as its heartbeat.
    ``principal``: the token it registered with (None or local: the Unix socket). The first
    token to register a new name owns it: another token's registration of it is refused
    (ValueError), and a restricted token's agent takes only its projects' jobs. A name
    known here with no owner is refused to every token until ``adopt_agent``."""
    from hillab.remote.registry import (
        mark_known,
        stations_digest,
        write_agent_inventory,
        write_owner_record,
    )

    assert dm.inventory is not None
    from hillab.remote.protocol import PROTOCOL_VERSION, consoles_back

    if named := body.get("consoles"):
        stations_of = body.get("stations") or []
        body = {
            **body,
            "stations": [
                consoles_back(s, named.get(f"{s.get('lab')}/{s['id']}")) for s in stations_of
            ],
        }
    if int(body.get("protocol") or 1) != PROTOCOL_VERSION:
        raise ValueError(
            f"agent {body['name']} speaks protocol {body.get('protocol')}, this daemon "
            f"{PROTOCOL_VERSION}: run the same hillab version on both"
        )
    name = body["name"]
    if body["url"] == "tunnel":
        url = dm.tunnels.url(name)
        if url is None:
            raise ValueError(f"agent {name}: its tunnel to this daemon isn't connected (yet)")
        tok_id = None if principal is None or getattr(principal, "local", False) else (principal.id)
        opener = dm._tunnel_openers.get(name)
        if tok_id is not None and opener != tok_id:
            raise ValueError(f"agent {name}: its tunnel was opened with another token")
        body = {**body, "url": url, "tunnel": True}
    now = time.monotonic()
    # the token it registers with; None over the Unix socket (as before)
    tok: Any = None if principal is None or getattr(principal, "local", False) else principal
    with dm._lock:
        a = dm.agents.get(name)
        owner = owner_token(dm, name)
        if tok is not None and owner not in (None, tok.id):
            raise ValueError(
                f"agent {name} is registered with another token: give this agent another "
                f"name, or on the coordinator run `hillab agent disown {name}` and then "
                f"`hillab agent adopt {name} --token <the new token>`"
            )
        # a name seen before with no owner (an agent from before owners were kept, or one
        # registered over the Unix socket) is adopted by an operator, never claimed (R-S1)
        if tok is not None and owner is None and known(dm, name):
            raise ValueError(adopt_hint(name))
        if tok is not None and owner is None:
            # a new name: the first token to register it owns it, from before anything
            # about it is written (a registration that fails half-way still leaves it owned)
            labs, projects = tok.labs, tok.projects
            dm._agent_owners[name] = {
                "token": tok.id,
                "labs": list(labs) if labs is not None else None,
                "projects": list(projects) if projects is not None else None,
            }
            write_owner_record(dm.agents_dir, name, dm._agent_owners[name])
        stations = sorted(f"{s.get('lab')}/{s['id']}" for s in body.get("stations") or [])
        digest = stations_digest(body)
        changed = (
            a is None
            or a.url != body["url"]
            or sorted(a.stations) != stations
            or a.key != body["key"]
            # an edit on the agent's host (labels, ports, power wiring): the scheduler
            # matches on these, so the coordinator's copy must follow
            or a.digest != digest
        )
        if changed:
            local = {s.qualified_id for s in dm.inventory.stations if s.agent is None}
            clash = sorted(set(stations) & local)
            if clash:
                raise ValueError(
                    f"agent {name}: stations already served by this host: {', '.join(clash)}"
                )
            others = {sid for n, o in dm.agents.items() if n != name for sid in o.stations}
            clash = sorted(set(stations) & others)
            if clash:
                raise ValueError(
                    f"agent {name}: stations already served by another agent: {', '.join(clash)}"
                )
            files, ids = write_agent_inventory(dm.agents_dir, body)
            fresh = Inventory.load_many(files) if files else Inventory()
            old_files = {str(f) for f in (a.files if a else [])}
            dm.inventory.stations[:] = [
                s
                for s in dm.inventory.stations
                if not (s.agent is not None and s.agent.name == name)
            ] + fresh.stations
            dm.inventory.sources[:] = [
                s for s in dm.inventory.sources if s not in old_files
            ] + fresh.sources
            if a is None:
                a = AgentState(name, body["url"])
                own(a, dm._agent_owners.get(name))
                dm.agents[name] = a
            a.url, a.stations, a.files, a.digest = body["url"], ids, files, digest
            a.tunnel = bool(body.get("tunnel"))
            added = [sid for sid in ids if dm.stations is None or sid not in dm.stations.info]
            if dm.stations is not None:
                for sid in ids:
                    dm.stations.add(sid)
            if added:
                from hillab import audit

                for sid in added:
                    audit.emit(
                        "station.added",
                        actor=audit.SYSTEM,
                        subject=audit.Subject("station", sid),
                        lab=sid.split("/", 1)[0] if "/" in sid else None,
                        agent=name,
                    )
            log.info(
                "agent %s registered from %s: %s", name, a.url, ", ".join(ids) or "no stations"
            )
        assert a is not None
        mark_known(dm.agents_dir, name)
        a.busy = list(body.get("busy") or [])
        profile = body.get("profile") or {}
        if profile and profile != a.profile:
            from hillab.remote.registry import write_profile

            write_profile(dm.agents_dir, name, profile)
            a.profile = profile
        pieces = _equipment(body.get("equipment"), set(a.stations))
        report_equipment = pieces != a.equipment or changed
        if pieces != a.equipment:
            from hillab.remote.registry import write_equipment

            write_equipment(dm.agents_dir, name, pieces)
            a.equipment = pieces
        a.key = body["key"]
        version = body.get("version", "")
        if version != a.version:  # once per release, not with every heartbeat
            a.version = version
            if a.other_release():
                from hillab import __version__

                log.warning(
                    "agent %s runs hillab %s, this coordinator %s: upgrade them together",
                    name,
                    version,
                    __version__,
                )
        if list(body.get("builds") or []) != a.builds:
            log.info("agent %s builds: %s", name, ", ".join(body.get("builds") or []) or "none")
        a.builds = list(body.get("builds") or [])
        a.holds = list(body.get("holds") or [])
        if list(body.get("runs") or []) != a.runs:
            log.info("agent %s runs: %s", name, ", ".join(body.get("runs") or []) or "none")
        a.runs = list(body.get("runs") or [])
        a.sandbox = body.get("sandbox") or None
        a.untrusted_only = bool(body.get("untrusted_only")) and a.sandbox is not None
        # it takes secrets for trusted attempts (decision 0016): never if untrusted-only
        a.secrets = bool(body.get("secrets")) and not a.untrusted_only
        a.last_seen = now
        back = a.lost
        a.lost = a.reconnecting = False
        absent = {str(k): str(v) for k, v in (body.get("absent") or {}).items() if k in a.stations}
    boards_gone(dm, list(a.stations), absent)
    if report_equipment:
        from hillab.sched.equipment import reported

        reported(dm, name, pieces)  # takes the daemon's lock: after it's released here
    if back:
        log.info("agent %s is back", name)
        if dm.stations is not None:
            for sid in a.stations:
                # suspect stations get a canary from the health loop now the agent answers
                dm.stations.note(sid, "agent_back", f"agent {name} reachable again", agent=name)
    return {"ok": True, "stations": a.stations}


CHECKS = ("usb", "ping", "tcp", "command")


def _equipment(raw: Any, own: set[str]) -> list[dict[str, Any]]:
    """An agent's shared equipment (decision 0039) as it reports it, kept to well-formed pieces
    and its own stations: an agent speaks for nothing else."""
    from hillab.station.equipment import parse

    out = []
    for p in raw if isinstance(raw, list) else []:
        try:
            kind, address = parse(str(p["id"]))
            behind = p.get("behind")
            if behind is not None:
                parse(str(behind))
        except (KeyError, TypeError, ValueError):
            continue
        out.append(
            {
                "id": f"{kind}:{address}",
                "kind": kind,
                "address": address,
                "name": p.get("name") if isinstance(p.get("name"), str) else None,
                "label": p.get("label") if isinstance(p.get("label"), str) else None,
                "behind": behind,
                "stations": sorted({str(x) for x in p.get("stations") or []} & own),
                "declared": "inventory" if p.get("declared") == "inventory" else "driver",
                **(
                    {"seen": str(p["seen"])[:64] if p["seen"] is not None else None}
                    if "seen" in p
                    else {}
                ),
                # the inventory's own check of it, by kind only
                **({"check": p["check"]} if p.get("check") in CHECKS else {}),
                # how long before it was missed it was last found (a plug, looked at now and then)
                **(
                    {"unseen_s": float(p["unseen_s"])}
                    if isinstance(p.get("unseen_s"), int | float)
                    else {}
                ),
            }
        )
    return sorted(out, key=lambda p: p["id"])


def connected_workers(dm: Daemon, project: Any = UNSET) -> list[Any]:
    """Connected agents that run jobs, for the engine: builds (decision 0011), tests and
    simulations (workers, decision 0015). ``project``: the run's (None: a local
    directory's); an agent whose token is restricted gets only runs it may act for."""
    from hillab.remote.registry import Worker

    with dm._lock:
        return [
            Worker(
                a.name,
                a.url,
                a.key,
                list(a.builds),
                list(a.holds),
                list(a.runs),
                a.sandbox,
                a.untrusted_only,
                secrets=a.secrets,
                # a lab-restricted token's worker: tests on those labs' stations only
                labs=list(a.token_labs)
                if a.token_id is not None and a.token_labs is not None
                else None,
            )
            for a in dm.agents.values()
            if (a.builds or a.runs)
            and a.link() == "ok"
            and (project is UNSET or a.takes_project(project, dm.config))
        ]


def free(dm: Daemon, sid: str) -> bool:
    """False while something on the agent's own host holds the station's lock, or its agent
    hasn't registered since the coordinator restarted: a job waits for it."""
    assert dm.inventory is not None
    try:
        st = dm.inventory.get(sid)
    except KeyError:
        return True
    if st.agent is None:
        return True
    a = dm.agents.get(st.agent.name)
    return a is None or (sid not in a.busy and a.link() != "reconnecting")


def agent_of(dm: Daemon, sid: str) -> str | None:
    """The agent that serves a station; None for one served here (or not known)."""
    if dm.inventory is None:
        return None
    try:
        st = dm.inventory.get(sid)
    except KeyError:
        return None
    return st.agent.name if st.agent is not None else None


def reachable(dm: Daemon, sid: str) -> bool:
    assert dm.inventory is not None
    try:
        st = dm.inventory.get(sid)
    except KeyError:
        return False
    if st.agent is None:
        return True
    a = dm.agents.get(st.agent.name)
    # An agent named in a static inventory file never registers: no heartbeats to judge by.
    return a is None or a.link() == "ok"


def board_grace(dm: Daemon) -> Any:
    """The coordinator's grace for missing boards (``health.board_check``), None: no check."""
    g = getattr(dm, "_board_grace", False)
    if g is False:
        from hillab.station.presence import Grace
        from hillab.util.timefmt import parse_duration

        raw = dm.config.health.board_check
        g = None if raw is None else Grace(parse_duration(raw))
        dm._board_grace = g  # type: ignore[attr-defined]
    return g


def boards_gone(dm: Daemon, scope: list[str], absent: dict[str, str]) -> None:
    """Idle stations whose board is off the USB bus (an agent's report for ``scope``, or this
    host's): suspect once missing for the grace, not when a job finds out. Their canary
    waits for the board, then returns them."""
    grace = board_grace(dm)
    if grace is None or dm.stations is None:
        return
    for sid, what in grace(scope, absent).items():
        i = dm.stations.info.get(sid)
        if i is None or i.state != "ready" or i.owner is not None:
            continue
        log.warning("station %s: its board isn't on USB (%s): suspect", sid, what)
        dm.stations.report_device_gone(sid, f"board not on USB: {what}")


def board_missing(dm: Daemon, sid: str) -> bool:
    """Its board was missing in the latest report: its canary would find nothing."""
    grace = board_grace(dm)
    return grace is not None and grace.missing(sid)


def _watch_local_boards(dm: Daemon) -> None:
    """The boards of stations the coordinator serves itself, as an agent reports its own."""
    if dm.inventory is None or dm.stations is None or board_grace(dm) is None:
        return
    from hillab.station.presence import check

    local = [s.qualified_id for s in dm.inventory.stations if s.agent is None]
    if not local:
        return
    busy = {sid for sid, i in dm.stations.info.items() if i.owner is not None}
    stations = [s for s in dm.inventory.stations if s.agent is None]
    boards_gone(dm, local, check(stations, busy))


def watch(dm: Daemon) -> None:
    """D19: an agent silent for protocol.LOST_S makes its free stations suspect. One not back
    yet since the coordinator restarted has longer (``AgentState.silence_limit``)."""
    from hillab.sched.equipment import watch_local

    n = 0
    while not dm.stop_event.wait(1.0):
        watch_local(dm)  # the hubs of stations served here: no agent reports them
        if (n := n + 1) % 5 == 0:
            _watch_local_boards(dm)  # and their boards, every 5 s
            end_dead_tunnels(dm)
        for a in list(dm.agents.values()):
            if a.lost or a.link() != "lost":
                continue
            a.lost = True
            log.warning(
                "agent %s: no heartbeat for %.0fs: its stations are suspect",
                a.name,
                a.silence_limit(),
            )
            if dm.stations is None:
                continue
            for sid in a.stations:
                if sid in dm.stations.info:
                    dm.stations.set_state(
                        sid,
                        "station_diagnosis",
                        f"agent {a.name} unreachable",
                        cause="agent_unreachable",
                        agent=a.name,
                    )
