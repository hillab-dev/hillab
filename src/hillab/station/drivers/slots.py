"""Slots (decisions 0021 and 0033): what a device can do, each a small Protocol.

A driver fills one slot. Every fact about a slot is in one :class:`Slot` record in ``TABLE``:
its Protocol (what the rest of HIL Lab calls), the methods an agent runs for the coordinator
through its generic call (so the coordinator needs no class per slot), the node attribute a
test reaches it by, and where the inventory names it. ``REMOTE``, ``PROTOCOLS``, ``NAMES``,
``DEVICE_SLOTS`` and ``INSTRUMENT_KINDS`` are derived from the table. Adding a slot is a new
Protocol, a row here and, for a device slot, its field on ``inventory.Device`` and its handle
on the node.

The console has no remote methods: it is a stream (``remote/agent.py``), and a console driver
is a :class:`~hillab.station.drivers.base.Console`.

``storage`` (SD mux, USB mass storage) and ``bootmode`` get their Protocols with their first
driver. The table is core's: a package can't add a slot.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from hillab.station.drivers.base import Flash, Power


@runtime_checkable
class Gpio(Protocol):
    """Bench-host lines wired to a device. Times are the bench host's clock (D20)."""

    def set(self, name: str, value: int | bool) -> float: ...
    def get(self, name: str) -> int: ...
    def wait_edge(
        self, name: str, edge: str = "both", timeout: str | float = 1.0, after: float | None = None
    ) -> float: ...


@runtime_checkable
class Meter(Protocol):
    """A current meter on a device's supply."""

    def read(self, duration: str | float = "10ms") -> float: ...
    def sample(self, rate: str | float = "10kHz", duration: str | float = "1s") -> Any: ...


@dataclass(frozen=True)
class Slot:
    """One slot. ``remote``: the methods an agent runs for it through its generic call.
    ``handle``: the node attribute a test reaches its driver by (``dut.power``), or None when
    the node offers the slot's methods itself (flash: ``dut.flash(image)``, ``dut.reset()``)
    or the slot is reached otherwise (an instrument, by id). ``device``: a device names its
    driver under this key in the inventory (``power:``); ``always``: such a device slot left
    out opens the ``none`` driver, since it is always called. ``instrument``: a station's
    instrument can be of this kind."""

    name: str
    protocol: type | None = None
    remote: tuple[str, ...] = ()
    handle: str | None = None
    device: bool = False
    always: bool = False
    instrument: bool = False


TABLE: tuple[Slot, ...] = (
    Slot("power", Power, ("on", "off", "cycle"), handle="power", device=True, always=True),
    # a Console subclass, not a Protocol; it streams, so it has no remote methods
    Slot("console", handle="console", device=True),
    # ``flash`` crosses as file digests, uploaded first; ``device_id`` reads a board-intrinsic id
    Slot(
        "flash",
        Flash,
        ("flash", "erase", "reset", "device_id"),
        device=True,
        always=True,
    ),
    Slot("gpio", Gpio, ("set", "get", "wait_edge"), handle="gpio", device=True),
    Slot("meter", Meter, ("read", "sample"), handle="meter", instrument=True),
    # anything else on a bench: no Protocol; its remote methods are its class's
    # (``instrument_ops``), and a test reaches it by id, ``dut.instruments["id"]``
    Slot("instrument", instrument=True),
)

SLOTS: dict[str, Slot] = {s.name: s for s in TABLE}
NAMES: tuple[str, ...] = tuple(SLOTS)
DEVICE_SLOTS: tuple[str, ...] = tuple(s.name for s in TABLE if s.device)
INSTRUMENT_KINDS: tuple[str, ...] = tuple(s.name for s in TABLE if s.instrument)
PROTOCOLS: dict[str, type] = {s.name: s.protocol for s in TABLE if s.protocol is not None}
REMOTE: dict[str, tuple[str, ...]] = {s.name: s.remote for s in TABLE if s.remote}

# Methods of a plain instrument never run remotely: lifecycle and the registry's own.
_NOT_REMOTE = frozenset({"close", "self_check", "requires", "files", "open"})


def instrument_ops(cls: type) -> tuple[str, ...]:
    """The methods an agent runs on a plain instrument (kind ``instrument``): its ``remote``
    attribute if it has one, else its public methods."""
    declared = getattr(cls, "remote", None)
    if declared is not None:
        return tuple(declared)
    return tuple(
        name
        for name, member in inspect.getmembers(cls, callable)
        if not name.startswith("_") and name not in _NOT_REMOTE and not isinstance(member, type)
    )


def wait_of(slot: str, op: str, args: list[Any], kwargs: dict[str, Any]) -> float:
    """How long a call may take on the board (its ``timeout`` or ``duration``, by name or
    position, defaults included), so the coordinator waits that long plus the link's time."""
    from hillab.util.timefmt import parse_duration

    proto = PROTOCOLS.get(slot)
    method = getattr(proto, op, None) if proto is not None else None
    values: dict[str, Any] = dict(kwargs)
    if method is not None:
        try:
            bound = inspect.signature(method).bind(None, *args, **kwargs)
            bound.apply_defaults()
            values = dict(bound.arguments)
        except TypeError:
            pass
    for key in ("timeout", "duration"):
        v = values.get(key)
        if v is not None:
            try:
                return parse_duration(v)
            except (TypeError, ValueError):
                return 0.0
    return 0.0
