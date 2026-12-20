"""Shared equipment (decision 0039): what several stations depend on that can fail by itself.

A piece's id is ``<kind>:<address>`` on its host (``hub:1-1.2``, ``hub-port:1-1.2#2``,
``plug:192.168.8.215``), and ``<agent>/<kind>:<address>`` across the lab (``pi/hub:1-1.2``).
Drivers declare what they use with an optional ``equipment(settings)`` hook returning
``EquipmentRef``s; an inventory file names pieces and adds what no driver can see. A station
depends on a piece directly, or through what that piece is behind.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from hillab.station.drivers.base import EquipmentRef
from hillab.station.inventory import EquipmentSpec, Inventory, Station

log = logging.getLogger(__name__)

LOCAL = "local"  # the agent name of stations served by the coordinator's own host
_ID = re.compile(r"^([a-z][a-z0-9-]*):(\S+)$")


def parse(piece_id: str) -> tuple[str, str]:
    """``(kind, address)`` of ``kind:address``."""
    m = _ID.match(piece_id)
    if m is None:
        raise ValueError(f"equipment id {piece_id!r} isn't <kind>:<address>")
    return m.group(1), m.group(2)


def qualify(agent: str | None, piece_id: str) -> str:
    return f"{agent or LOCAL}/{piece_id}"


def split(qualified: str) -> tuple[str, str]:
    """``(agent, kind:address)`` of ``agent/kind:address``."""
    agent, sep, pid = qualified.partition("/")
    if not sep:
        raise ValueError(f"equipment {qualified!r}: name it as <agent>/<kind>:<address>")
    parse(pid)
    return agent, pid


@dataclass
class Piece:
    id: str  # kind:address, on its host
    kind: str
    address: str
    name: str | None = None
    label: str | None = None
    behind: str | None = None
    stations: list[str] = field(default_factory=list)  # qualified ids, through what's behind
    declared: str = "driver"  # or "inventory": only the inventory names it (no driver checks it)

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "address": self.address,
            "name": self.name,
            "label": self.label,
            "behind": self.behind,
            "stations": sorted(self.stations),
            "declared": self.declared,
        }


def driver_refs(station: Station) -> list[EquipmentRef]:
    """What the station's drivers say they depend on, from their settings alone."""
    from hillab.station.drivers import registry
    from hillab.station.drivers.slots import DEVICE_SLOTS

    def of(slot: str, driver: str | None, settings: dict[str, Any]) -> list[EquipmentRef]:
        if not driver or driver == "none":
            return []
        hook = getattr(registry.lookup(slot, driver), "equipment", None)
        if hook is None:
            return []
        try:
            return [r for r in hook(settings) if isinstance(r, EquipmentRef)]
        except Exception as e:  # a plug-in's hook: never in the way of serving the station
            log.warning(
                "%s %s.%s: its equipment hook failed: %s", station.qualified_id, slot, driver, e
            )
            return []

    out: list[EquipmentRef] = []
    for d in station.devices:
        for slot in DEVICE_SLOTS:
            cfg = getattr(d, slot)
            if cfg is not None:
                out += of(slot, cfg.driver, dict(cfg.settings))
    for inst in station.instruments:
        out += of(inst.kind, inst.driver, dict(inst.model_extra or {}))
    return out


def topology(stations: list[Station], specs: list[EquipmentSpec] | None = None) -> list[Piece]:
    """Every piece the stations depend on, each with the stations behind it (directly or
    through other pieces). ``specs``: what the inventory files name."""
    pieces: dict[str, Piece] = {}
    direct: dict[str, set[str]] = {}

    def add(pid: str, declared: str, behind: str | None = None, name: str | None = None) -> Piece:
        kind, address = parse(pid)
        p = pieces.get(pid)
        if p is None:
            p = pieces[pid] = Piece(pid, kind, address, declared=declared)
        elif declared == "driver":
            p.declared = "driver"
        p.behind = p.behind or behind
        p.name = p.name or name
        return p

    for st in stations:
        for ref in driver_refs(st):
            add(ref.id, "driver", ref.behind, ref.name)
            direct.setdefault(ref.id, set()).add(st.qualified_id)
        for pid in st.equipment:
            add(pid, "inventory")
            direct.setdefault(pid, set()).add(st.qualified_id)
    for spec in specs or []:
        p = add(spec.id, "inventory")
        # the inventory's word wins: a name, a label, and what it's behind that no driver sees
        p.name, p.label = spec.name or p.name, spec.label or p.label
        p.behind = spec.behind or p.behind
        direct.setdefault(spec.id, set()).update(spec.stations)
    # what a piece is behind is a piece too, even when nothing else names it
    for p in list(pieces.values()):
        if p.behind is not None and p.behind not in pieces:
            add(p.behind, "inventory")
    for pid, sids in direct.items():
        seen: set[str] = set()
        cur: str | None = pid
        while cur is not None and cur not in seen:
            seen.add(cur)
            pieces[cur].stations = sorted(set(pieces[cur].stations) | sids)
            cur = pieces[cur].behind
    return sorted(pieces.values(), key=lambda p: p.id)


def of_inventory(inventory: Inventory) -> list[Piece]:
    """The topology of an inventory's own stations (an agent's, or a coordinator's local ones)."""
    return topology([s for s in inventory.stations if s.agent is None], inventory.equipment)


def chain(pieces: dict[str, Piece], pid: str) -> list[str]:
    """``pid`` and every piece it's behind, nearest first."""
    out: list[str] = []
    cur: str | None = pid
    while cur is not None and cur in pieces and cur not in out:
        out.append(cur)
        cur = pieces[cur].behind
    return out
