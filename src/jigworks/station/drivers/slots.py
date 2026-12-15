"""Slots (decision 0021): what a device can do, each a small Protocol.

A driver fills one slot. The Protocols say what the rest of Jigworks calls; ``REMOTE`` says
which of those methods an agent runs for the coordinator through its generic call, so the
coordinator needs no class per slot. The console is not here: it is a stream
(``remote/agent.py``), and a console driver is a :class:`~jigworks.station.drivers.base.Console`.

``storage`` (SD mux, USB mass storage) and ``bootmode`` get their Protocols with their first
driver.
"""

from __future__ import annotations

import inspect
from typing import Any, Protocol, runtime_checkable

from jigworks.station.drivers.base import Flash, Power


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


PROTOCOLS: dict[str, type] = {"power": Power, "flash": Flash, "gpio": Gpio, "meter": Meter}

# The methods an agent runs for each slot. Flash's ``flash`` is among them: its image crosses
# as file digests, uploaded first. ``device_id`` reads a board-intrinsic id.
REMOTE: dict[str, tuple[str, ...]] = {
    "power": ("on", "off", "cycle"),
    "flash": ("flash", "erase", "reset", "device_id"),
    "gpio": ("set", "get", "wait_edge"),
    "meter": ("read", "sample"),
}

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
    from jigworks.util.timefmt import parse_duration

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
