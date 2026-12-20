"""The lab's shared equipment (decision 0039), as the coordinator sees it: each agent's pieces,
and those of the stations it serves itself, under lab-wide ids (``pi/hub:1-1.2``)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hillab.station.equipment import LOCAL, Piece, of_inventory, qualify

if TYPE_CHECKING:
    from hillab.sched.daemon import Daemon
    from hillab.station.inventory import Inventory


def lab_pieces(
    agents: dict[str, list[dict[str, Any]]], local: list[Piece] | None = None
) -> list[dict[str, Any]]:
    """Every piece, with its agent and lab-wide id; ``behind`` lab-wide too."""
    by_agent = dict(agents)
    if local:
        by_agent[LOCAL] = [p.as_json() for p in local]
    out = []
    for agent, pieces in sorted(by_agent.items()):
        for p in pieces:
            out.append(
                {
                    **p,
                    "id": qualify(agent, p["id"]),
                    "agent": agent,
                    "behind": qualify(agent, p["behind"]) if p.get("behind") else None,
                }
            )
    return sorted(out, key=lambda p: p["id"])


def of_daemon(dm: Daemon) -> list[dict[str, Any]]:
    with dm._lock:
        agents = {name: list(a.equipment) for name, a in dm.agents.items() if a.equipment}
    return lab_pieces(agents, of_inventory(dm.inventory) if dm.inventory else None)


def of_home(agents_dir: Any, inventory: Inventory | None) -> list[dict[str, Any]]:
    """What the CLI sees without the daemon: the agents' last reports and the local stations."""
    from hillab.remote.registry import read_equipment

    return lab_pieces(read_equipment(agents_dir), of_inventory(inventory) if inventory else None)


def tree(pieces: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    """The pieces as an indented tree, each under what it's behind: ``(depth, piece)``."""
    ids = {p["id"] for p in pieces}
    under: dict[str | None, list[dict[str, Any]]] = {}
    for p in pieces:
        parent = p["behind"] if p["behind"] in ids else None
        under.setdefault(parent, []).append(p)
    out: list[tuple[int, dict[str, Any]]] = []
    seen: set[str] = set()

    def walk(parent: str | None, depth: int) -> None:
        for p in under.get(parent, []):
            if p["id"] in seen:
                continue
            seen.add(p["id"])
            out.append((depth, p))
            walk(p["id"], depth + 1)

    walk(None, 0)
    out += [(0, p) for p in pieces if p["id"] not in seen]  # a cycle in the inventory
    return out
