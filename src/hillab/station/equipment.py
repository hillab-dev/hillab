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
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from hillab.station import checks
from hillab.station.drivers.base import EquipmentRef
from hillab.station.inventory import EquipmentSpec, Inventory, Station
from hillab.util.timefmt import parse_duration

log = logging.getLogger(__name__)

LOCAL = "local"  # the agent name of stations served by the coordinator's own host
HUBS = ("hub", "hub-port")  # what the system's own USB list answers for, at once
LOOK_S = 15.0  # how often anything else is looked at (a plug asked over the network)
LOOK_AGAIN_S = 5.0  # and sooner after a miss
MISSES = 2  # looks in a row that must miss before such a piece has gone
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
    spec: EquipmentSpec | None = None  # the inventory's word on it

    @property
    def check(self) -> str | None:
        """The inventory's own check, by its kind (``ping``): what it runs stays on this host."""
        return self.spec.check.kind if self.spec is not None and self.spec.check else None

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
            "check": self.check,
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
        if spec.check is not None or p.spec is None:
            p.spec = spec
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


def _declarers(stations: list[Station], pid: str) -> list[tuple[type, dict[str, Any]]]:
    """The driver classes (with their settings) that declare piece ``pid``."""
    from hillab.station.drivers import registry
    from hillab.station.drivers.slots import DEVICE_SLOTS

    out = []
    for st in stations:
        configs = [
            (slot, getattr(d, slot))
            for d in st.devices
            for slot in DEVICE_SLOTS
            if getattr(d, slot)
        ]
        configs += [(i.kind, i) for i in st.instruments]
        for slot, cfg in configs:
            settings = (
                dict(cfg.settings) if hasattr(cfg, "settings") else dict(cfg.model_extra or {})
            )
            cls = registry.lookup(slot, cfg.driver)
            hook = getattr(cls, "equipment", None)
            if cls is None or hook is None:
                continue
            try:
                if any(r.id == pid for r in hook(settings)):
                    out.append((cls, settings))
            except Exception:  # its hook failed: it declares nothing
                continue
    return out


def _own_check(spec: EquipmentSpec) -> checks.Result:
    assert spec.check is not None
    return checks.run(spec.check, spec._source.parent if spec._source else None)


def check(
    stations: list[Station], pid: str, specs: list[EquipmentSpec] | None = None
) -> tuple[bool | None, str]:
    """Run piece ``pid``'s check, which changes nothing (decision 0039): the inventory's, or
    the declaring driver's ``equipment_check``. None: nothing here can check it."""
    for spec in specs or []:
        if spec.id == pid and spec.check is not None:
            ok, message, _ = _own_check(spec)
            return ok, message
    for cls, settings in _declarers(stations, pid):
        hook = getattr(cls, "equipment_check", None)
        if hook is not None:
            try:
                ok, message = hook(pid, settings)
            except Exception as e:
                return False, f"its check failed: {e}"
            return bool(ok), str(message)
    return None, f"no driver here checks {pid}"


def seen(stations: list[Station], pieces: list[Piece]) -> dict[str, str | None]:
    """What's seen of each piece now (a hub's bus address; None: gone), by the inventory's own
    check or its driver, for those that have one that can tell."""
    out: dict[str, str | None] = {}
    for p in pieces:
        if p.spec is not None and p.spec.check is not None:
            ok, _, token = _own_check(p.spec)
            if ok is not None:
                out[p.id] = token
            continue
        for cls, settings in _declarers(stations, p.id):
            hook = getattr(cls, "equipment_seen", None)
            if hook is None:
                continue
            try:
                token = hook(p.id, settings)
            except Exception:
                continue
            if token != "":
                out[p.id] = token
            break
    return out


def _every(piece: Piece) -> float:
    """How often a piece is looked at."""
    if piece.spec is not None and piece.spec.check is not None:
        return parse_duration(piece.spec.check.every)
    return LOOK_S


@dataclass
class _Look:
    """The latest looks at one piece that takes time to answer."""

    due: float = 0.0
    running: bool = False
    known: bool = False  # ``token`` holds an answer
    token: str | None = None
    misses: int = 0
    good_at: float = 0.0  # when the last look that found it began
    unseen_s: float = 0.0  # how long before it was called gone it was last found


class Watch:
    """What's seen of a host's pieces, for its regular report: hubs are looked up on the spot,
    and everything else in the background, so a plug that doesn't answer can't delay the report.
    So is anything the inventory has its own check for. Such a piece has gone after ``MISSES``
    looks in a row miss it."""

    def __init__(self, clock: Any = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._looks: dict[str, _Look] = {}

    def report(self, stations: list[Station], pieces: list[Piece]) -> list[dict[str, Any]]:
        """The pieces as the coordinator is told of them, with what's seen of each now."""
        quick = [p for p in pieces if p.kind in HUBS and p.check is None]
        slow = {p.id: p for p in pieces if p.kind not in HUBS or p.check is not None}
        now = seen(stations, quick)
        for p in slow.values():
            self._start(stations, p)
        out = []
        for p in pieces:
            d = p.as_json()
            if p.id in now:
                d["seen"] = now[p.id]
            elif p.id in slow:
                with self._lock:
                    look = self._looks.get(p.id)
                    if look is not None and look.known:
                        d["seen"] = look.token
                        if look.token is None:
                            d["unseen_s"] = look.unseen_s
            out.append(d)
        return out

    def _start(self, stations: list[Station], piece: Piece) -> None:
        with self._lock:
            look = self._looks.setdefault(piece.id, _Look())
            if look.running or self._clock() < look.due:
                return
            look.running = True
        threading.Thread(
            target=self._look, args=(stations, piece, look), name=f"look {piece.id}", daemon=True
        ).start()

    def _look(self, stations: list[Station], piece: Piece, look: _Look) -> None:
        began = self._clock()
        found: dict[str, str | None] = {}
        try:
            found = seen(stations, [piece])
        finally:
            with self._lock:
                self._note(look, began, found.get(piece.id, ""), _every(piece))

    def _note(self, look: _Look, began: float, token: str | None, every: float) -> None:
        now = self._clock()
        look.running, look.due = False, now + every
        if token == "":  # its driver can't tell: what was known stands
            return
        if token is not None:
            look.known, look.token, look.misses, look.good_at = True, token, 0, began
            return
        look.misses += 1
        look.due = now + LOOK_AGAIN_S
        if look.misses >= MISSES and (not look.known or look.token is not None):
            look.unseen_s = round(now - look.good_at, 1) if look.good_at else 0.0
            look.known, look.token = True, None


def one_point(stations: list[Any], pieces: list[Piece]) -> list[str]:
    """Pieces every station of one board type sits behind (two at least): a fault there takes the
    board type out entirely. The lowest such piece is named, once per board."""
    boards: dict[str, set[str]] = {}
    for st in stations:
        if b := st.labels.get("board"):
            boards.setdefault(b, set()).add(st.qualified_id)
    out = []
    for board, sids in sorted(boards.items()):
        if len(sids) < 2:
            continue
        covering = [p for p in pieces if sids <= set(p.stations)]
        if covering:
            by_id = {q.id: q for q in pieces}
            # the nearest to the boards: fewest stations, then deepest (a hub, not its port)
            p = min(covering, key=lambda p: (len(p.stations), -len(chain(by_id, p.id))))
            out.append(
                f"every {board} station ({len(sids)}) is behind {p.id}: one fault there takes "
                "them all out; move one behind other equipment"
            )
    return out
