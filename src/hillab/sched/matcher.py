"""Matching jobs to stations.

1. Filter stations by state ``ready`` and by every label in the job's selector.
2. A multi-node topology on the lab: one station per role, each matching that role's selector
   (``role_candidates``), all in one lab, or on one bench host for a topology with
   ``same_host`` (``together``), leased together or not at all (the engine).
3. Prefer the best recent health score, then least recently used.
4. If no station in inventory could ever match, the job is ``unschedulable``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from hillab.plan.selectors import Selector, parse_requires
from hillab.station.inventory import Device, Inventory, Station


@dataclass(frozen=True)
class Candidate:
    station: Station
    device: Device


def could_match(inventory: Inventory, requires: object, target: str | None) -> list[Candidate]:
    """Every station/device that could ever run this job, regardless of state."""
    selectors = parse_requires(requires)
    sel: Selector = selectors[0]  # single-node in the POC
    out = []
    for st in inventory.stations:
        for d in st.devices:
            if target is not None and not st.runs(d, target):
                continue
            if sel.matches(st.device_labels(d)):
                out.append(Candidate(st, d))
                break
    return out


def role_selectors(requires: object, roles: list[str]) -> dict[str, Selector]:
    """Each topology role's selector: a ``requires`` list names roles (a role it doesn't name
    takes any device); a map applies to every role."""
    selectors = parse_requires(requires)
    if isinstance(requires, list):
        by_role = {s.role: s for s in selectors}
        return {r: by_role.get(r, Selector((), role=r)) for r in roles}
    return {r: selectors[0] for r in roles}


def role_candidates(
    inventory: Inventory, requires: object, target: str | None, roles: list[str]
) -> dict[str, list[Candidate]]:
    """For each role, every station/device that could ever take it (one device per station)."""
    out: dict[str, list[Candidate]] = {}
    for role, sel in role_selectors(requires, roles).items():
        cands = []
        for st in inventory.stations:
            for d in st.devices:
                if target is not None and not st.runs(d, target):
                    continue
                if sel.matches(st.device_labels(d)):
                    cands.append(Candidate(st, d))
                    break
        out[role] = cands
    return out


def assign(by_role: dict[str, list[Candidate]]) -> dict[str, Candidate] | None:
    """A distinct station for every role (bipartite matching; each role's candidates in order
    of preference), or None if there's no such assignment."""
    match: dict[str, tuple[str, Candidate]] = {}  # station -> (role, candidate)

    def take(role: str, seen: set[str]) -> bool:
        for c in by_role[role]:
            sid = c.station.qualified_id
            if sid in seen:
                continue
            seen.add(sid)
            if sid not in match or take(match[sid][0], seen):
                match[sid] = (role, c)
                return True
        return False

    if not all(take(r, set()) for r in by_role):
        return None
    return {role: c for role, c in match.values()}


def together(
    by_role: dict[str, list[Candidate]], same_host: bool = False
) -> list[dict[str, list[Candidate]]]:
    """``by_role`` split into the places that could hold every role on its own (ignoring
    state): labs (decision 0014: radio and timing between sites mean nothing), or with
    ``same_host`` one bench host of a lab. In the order of their best candidate."""

    def place(c: Candidate) -> tuple[str, str]:
        if not same_host:
            return c.station.lab, ""
        agent = c.station.agent  # None: the coordinator's own host
        return c.station.lab, agent.name if agent is not None else ""

    places = list(dict.fromkeys(place(c) for cs in by_role.values() for c in cs))

    def first(at: tuple[str, str]) -> int:
        """The best rank any of the place's candidates has in a role's preference order."""
        return min(
            next((i for i, c in enumerate(cs) if place(c) == at), len(cs))
            for cs in by_role.values()
        )

    split = [
        {r: [c for c in cs if place(c) == at] for r, cs in by_role.items()}
        for at in sorted(places, key=first)
    ]
    return [g for g in split if assign(g) is not None]


def assign_together(
    by_role: dict[str, list[Candidate]], same_host: bool = False
) -> dict[str, Candidate] | None:
    """``assign``, with every role's station from the same lab, or the same bench host."""
    if not by_role:
        return {}
    return next((assign(g) for g in together(by_role, same_host)), None)


def choose(
    candidates: Iterable[Candidate],
    *,
    is_available: Callable[[str], bool],
    health: Callable[[str], float],
    last_used: Callable[[str], float],
    exclude: set[str] | None = None,
) -> Candidate | None:
    """Best available candidate: lowest station-diagnosis rate, then least recently used."""
    exclude = exclude or set()
    avail = [
        c
        for c in candidates
        if c.station.qualified_id not in exclude and is_available(c.station.qualified_id)
    ]
    if not avail:
        return None
    avail.sort(
        key=lambda c: (
            health(c.station.qualified_id),
            last_used(c.station.qualified_id),
            c.station.qualified_id,
        )
    )
    return avail[0]
