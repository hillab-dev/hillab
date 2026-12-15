"""The driver registry (decision 0021): every driver, built-in or installed, by slot and name.

A driver registers in the ``jigworks.drivers`` entry-point group as ``<slot>.<name>``, e.g.
``power.uhubctl = "jigworks.station.drivers.uhubctl:UhubctlPower"``. Jigworks's own drivers
register there too. An inventory's ``driver:`` may instead be a ``module:Class`` path, for a
driver kept in a lab's repository before it is packaged.

A driver class says what it is with attributes, read without opening anything:

* ``slot`` and ``name``: as its entry name;
* ``maturity``: ``proven`` (it has run on the reference bench) or ``experimental`` (the
  default when it doesn't say);
* ``requires(settings)`` (optional): what it needs from the host (decision 0009);
* ``files(files)`` (optional, flash): which of an image's files it reads.

It is opened with its settings as keyword arguments, plus whichever of these its constructor
names: ``actions`` (the action log), ``exec_`` (runs tools; tests replace it), ``log_path``
(a console's log) and ``serial`` (the device's serial number, unless the settings give one).

``JIGWORKS_PLUGINS`` does not limit drivers: a driver is part of a bench, not of the service.
"""

from __future__ import annotations

import importlib
import inspect
import logging
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from jigworks.station.drivers.base import Action, ActionLog, DriverError, Exec, default_exec
from jigworks.util.timefmt import iso

log = logging.getLogger(__name__)

GROUP = "jigworks.drivers"
# What a driver can be: a device's capabilities, and a station's instruments. ``instrument`` is
# anything else on a bench, with no Protocol of its own.
SLOTS = ("power", "console", "flash", "gpio", "meter", "instrument")
MATURITY = ("proven", "experimental")


@dataclass(frozen=True)
class DriverInfo:
    slot: str
    name: str
    cls: type
    source: str  # the distribution and version that provide it, or the module path

    @property
    def maturity(self) -> str:
        return maturity(self.cls)


def maturity(cls: type) -> str:
    m = getattr(cls, "maturity", "experimental")
    return m if m in MATURITY else "experimental"


_loaded: dict[tuple[str, str], DriverInfo] | None = None
_failed: dict[tuple[str, str], str] = {}


def _load() -> dict[tuple[str, str], DriverInfo]:
    global _loaded
    if _loaded is not None:
        return _loaded
    found: dict[tuple[str, str], DriverInfo] = {}
    for ep in entry_points(group=GROUP):
        slot, _, name = ep.name.partition(".")
        key = (slot, name)
        dist = getattr(ep, "dist", None)
        source = f"{dist.name} {dist.version}" if dist is not None else ep.value
        if slot not in SLOTS or not name:
            _failed[key] = f"entry {ep.name!r} is not <slot>.<name> with a slot of {SLOTS}"
            log.warning("driver %s (%s): %s", ep.name, source, _failed[key])
            continue
        try:
            cls = ep.load()
        except Exception as e:  # a broken driver must not take the rest down
            _failed[key] = f"{type(e).__name__}: {e}"
            log.warning("driver %s (%s) did not load: %s", ep.name, source, _failed[key])
            continue
        if (getattr(cls, "slot", slot), getattr(cls, "name", name)) != key:
            _failed[key] = (
                f"{ep.value} says it is {getattr(cls, 'slot', None)}.{getattr(cls, 'name', None)}"
            )
            log.warning("driver %s (%s): %s", ep.name, source, _failed[key])
            continue
        if key in found:
            log.warning("driver %s: %s and %s both provide it", ep.name, found[key].source, source)
            continue
        found[key] = DriverInfo(slot, name, cls, source)
    _loaded = found
    return found


def reset() -> None:
    """Forget what was loaded (tests that install a driver)."""
    global _loaded
    _loaded = None
    _failed.clear()


def drivers() -> list[DriverInfo]:
    """Every installed driver, by slot then name."""
    return sorted(_load().values(), key=lambda d: (SLOTS.index(d.slot), d.name))


def failed() -> dict[str, str]:
    """Drivers that are registered but didn't load, ``slot.name`` -> why."""
    _load()
    return {f"{s}.{n}": why for (s, n), why in _failed.items()}


def lookup(slot: str, name: str | None) -> type | None:
    """The class of driver ``name`` for ``slot``, or None if there's no such driver."""
    if not name:
        return None
    try:
        return find(slot, name)
    except DriverError:
        return None


def find(slot: str, name: str) -> type:
    """The class of driver ``name`` for ``slot``; ``unknown_driver`` if there's none."""
    if ":" in name:  # a module:Class path
        module, _, attr = name.partition(":")
        try:
            cls = getattr(importlib.import_module(module), attr)
        except (ImportError, AttributeError) as e:
            raise DriverError(
                f"{slot} driver {name!r} did not load: {e}", code="unknown_driver"
            ) from e
        declared = getattr(cls, "slot", slot)
        if declared != slot:
            raise DriverError(
                f"{name} is a {declared} driver, not a {slot} driver", code="bad_config"
            )
        return cls
    info = _load().get((slot, name))
    if info is None:
        why = _failed.get((slot, name))
        raise DriverError(
            f"unknown {slot} driver {name!r}" + (f" (it did not load: {why})" if why else ""),
            code="unknown_driver",
            detail=why,
        )
    return info.cls


def make(
    slot: str,
    name: str,
    settings: dict[str, Any],
    *,
    actions: ActionLog,
    exec_: Exec = default_exec,
    serial: str | None = None,
    log_path: Path | None = None,
) -> Any:
    """Open driver ``name`` for ``slot`` with ``settings`` (see the module's docstring)."""
    cls = find(slot, name)
    kwargs = dict(settings)
    params = inspect.signature(cls).parameters
    if "serial" in params:
        if serial and "serial" not in kwargs:
            kwargs["serial"] = serial
    else:
        kwargs.pop("serial", None)
    if "exec_" in params:
        kwargs["exec_"] = exec_
    if "log_path" in params:
        kwargs["log_path"] = log_path
    kwargs["actions"] = actions
    try:
        bound = inspect.signature(cls).bind(**kwargs)
    except TypeError as e:  # a missing or unknown setting: the inventory's fault
        raise DriverError(f"{slot} driver {name!r}: {e}", code="bad_config") from None
    if maturity(cls) == "experimental":
        note_experimental(slot, name, cls, actions)
    return cls(*bound.args, **bound.kwargs)


def note_experimental(slot: str, name: str, cls: type, actions: ActionLog) -> None:
    why = getattr(cls, "experimental_because", "not yet proven on the reference bench")
    actions.add(
        Action(
            at=iso(),
            driver=name,
            action="experimental",
            detail=f"{slot} driver {name!r} is experimental: {why}",
        )
    )
