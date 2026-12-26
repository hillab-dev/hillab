"""The driver registry (decision 0021): every driver, built-in or installed, by slot and name.

A driver registers in the ``hillab.drivers`` entry-point group as ``<slot>.<name>``, e.g.
``power.uhubctl = "hillab.station.drivers.uhubctl:UhubctlPower"``. HIL Lab's own drivers
register there too. An inventory's ``driver:`` may instead be a ``module:Class`` path, for a
driver kept in a lab's repository before it is packaged.

A driver class says what it is with attributes, read without opening anything:

* ``slot`` and ``name``: as its entry name;
* ``api`` (optional): the driver API version it was written against, 1 when it doesn't say;
  one this HIL Lab doesn't support doesn't load (decision 0029);
* ``maturity``: ``proven`` (it has run on the reference bench) or ``experimental`` (the
  default when it doesn't say);
* ``requires(settings)`` (optional): what it needs from the host (decision 0009);
* ``files(files)`` (optional, flash): which of an image's files it reads;
* ``diagnoses`` (optional): its own error codes, ``{code: (diagnosis, kind)}`` with a kind of
  ``station``, ``code``, ``test`` or ``info``. A driver that gives a core code another meaning
  doesn't load;
* ``usb_ids`` (optional): the USB devices it recognizes, ``(vendor, product, family)`` with
  four-digit hex ids, ``product`` None for any of the vendor's, and ``family`` the board family
  ``hillab init`` writes a station for (``nrf``, ``esp32``) or None. ``hillab init``'s
  detection and its udev rule read them (``usb_ids()``);
* ``Settings`` (optional): a pydantic model of its settings. Without one, the model is made
  from its constructor's parameters and their annotations. Either way an unknown setting is
  dropped with a warning (``check_settings``), unless the constructor takes ``**kwargs`` (the
  fakes do).

It is opened with its settings as keyword arguments, plus whichever of these its constructor
names: ``actions`` (the action log), ``exec_`` (runs tools; tests replace it), ``log_path``
(a console's log) and ``serial`` (the device's serial number, unless the settings give one).

``HILLAB_PLUGINS`` does not limit drivers: a driver is part of a bench, not of the service.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import typing
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError, create_model

from hillab import extensions
from hillab.station.drivers.base import Action, ActionLog, DriverError, Exec, default_exec
from hillab.station.drivers.slots import NAMES
from hillab.util.timefmt import iso

log = logging.getLogger(__name__)

GROUP = extensions.DRIVERS
# What a driver can be: a device's capabilities, and a station's instruments (``slots.TABLE``).
# ``instrument`` is anything else on a bench, with no Protocol of its own.
SLOTS = NAMES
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
        refused = extensions.api_refusal(GROUP, cls)
        if refused:
            _failed[key] = refused
            log.warning("driver %s (%s): %s", ep.name, source, refused)
            continue
        if key in found:
            log.warning("driver %s: %s and %s both provide it", ep.name, found[key].source, source)
            continue
        clash = _diagnoses_clash(cls, found.values())
        if clash:
            _failed[key] = clash
            log.warning("driver %s (%s): %s", ep.name, source, clash)
            continue
        found[key] = DriverInfo(slot, name, cls, source)
    _loaded = found
    _codes.clear()
    for info in found.values():
        _codes.update(_table(info.cls))
    return found


KINDS = ("station", "code", "test", "info")
_codes: dict[str, tuple[str, str]] = {}


def _table(cls: type) -> dict[str, tuple[str, str]]:
    raw = getattr(cls, "diagnoses", None) or {}
    return {str(k): (str(v[0]), str(v[1])) for k, v in dict(raw).items()}


def _diagnoses_clash(cls: type, others: Any) -> str | None:
    """Why a driver's ``diagnoses`` can't be taken, or None."""
    from hillab.testkit.diagnosers import CORE_CODES, STATION_CODES

    try:
        table = _table(cls)
    except (TypeError, ValueError, IndexError):
        return "its diagnoses are not {code: (diagnosis, kind)}"
    for code, (diag, kind) in table.items():
        if kind not in KINDS:
            return f"diagnosis {code!r} has kind {kind!r}, not one of {KINDS}"
        core = STATION_CODES.get(code) or ((code, "station") if code in CORE_CODES else None)
        if core is not None and core != (diag, kind):
            return f"it gives the core code {code!r} another meaning ({diag}, {kind})"
        for other in others:
            theirs = _table(other.cls).get(code)
            if theirs is not None and theirs != (diag, kind):
                return f"driver {other.slot}.{other.name} gives {code!r} another meaning"
    return None


def diagnosis_for(code: str) -> tuple[str, str] | None:
    """An installed driver's ``(diagnosis, kind)`` for an error code, or None."""
    _load()
    return _codes.get(code)


def reset() -> None:
    """Forget what was loaded (tests that install a driver)."""
    global _loaded
    _loaded = None
    _failed.clear()
    _codes.clear()


def drivers() -> list[DriverInfo]:
    """Every installed driver, by slot then name."""
    return sorted(_load().values(), key=lambda d: (SLOTS.index(d.slot), d.name))


@dataclass(frozen=True)
class UsbId:
    """A USB device a driver recognizes (its ``usb_ids``). ``product`` None: any of the
    vendor's. ``driver``: the driver's ``slot.name``."""

    vendor: str
    product: str | None
    family: str | None
    driver: str


def _hex4(v: Any) -> str:
    s = str(v).lower().removeprefix("0x")
    if len(s) != 4 or any(c not in "0123456789abcdef" for c in s):
        raise ValueError(f"{v!r} is not a four-digit hex USB id")
    return s


def usb_ids() -> list[UsbId]:
    """The USB devices installed drivers recognize, by driver (slot, then name). A malformed
    entry is logged and left out; it doesn't stop the driver loading."""
    out: list[UsbId] = []
    for info in drivers():
        for entry in getattr(info.cls, "usb_ids", None) or ():
            try:
                vendor, product, *rest = entry
                family = rest[0] if rest else None
                out.append(
                    UsbId(
                        _hex4(vendor),
                        None if product is None else _hex4(product),
                        None if family is None else str(family),
                        f"{info.slot}.{info.name}",
                    )
                )
            except (TypeError, ValueError) as e:
                log.warning("driver %s.%s: usb_ids entry %r: %s", info.slot, info.name, entry, e)
    return out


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
        except Exception as e:  # any import failure is this driver's, never the inventory's load
            raise DriverError(
                f"{slot} driver {name!r} did not load: {e}", code="unknown_driver"
            ) from e
        refused = extensions.api_refusal(GROUP, cls)
        if refused:
            raise DriverError(
                f"{slot} driver {name!r} did not load: {refused}", code="unknown_driver"
            )
        declared = getattr(cls, "slot", slot)
        if declared != slot:
            raise DriverError(
                f"{name} is a {declared} driver, not a {slot} driver", code="bad_config"
            )
        clash = _diagnoses_clash(cls, _load().values())
        if clash:
            raise DriverError(f"{slot} driver {name!r}: {clash}", code="bad_config")
        _codes.update(_table(cls))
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


# Constructor parameters that are not settings: what ``make`` passes itself.
_PASSED = frozenset({"actions", "exec_", "log_path"})
_models: dict[type, type[BaseModel]] = {}


def settings_model(cls: type) -> type[BaseModel]:
    """The driver's settings as a pydantic model: its ``Settings``, else one made from its
    constructor."""
    explicit = getattr(cls, "Settings", None)
    if isinstance(explicit, type) and issubclass(explicit, BaseModel):
        return explicit
    if cls in _models:
        return _models[cls]
    try:
        hints = typing.get_type_hints(cls.__init__, include_extras=True)
    except Exception:  # an annotation that doesn't resolve: check names, not types
        hints = {}
    fields: dict[str, Any] = {}
    extra = "forbid"
    for p in inspect.signature(cls).parameters.values():
        if p.kind is p.VAR_KEYWORD:
            extra = "allow"
        elif p.kind is not p.VAR_POSITIONAL and p.name not in _PASSED:
            default = ... if p.default is p.empty else p.default
            fields[p.name] = (hints.get(p.name, Any), default)
    model = create_model(
        f"{cls.__name__}Settings",
        __config__=ConfigDict(
            extra=extra,
            arbitrary_types_allowed=True,
            # a string setting written as a YAML number (`offset: 0x10000`, `serial: 683123456`)
            # loads, as it did when drivers took str() of their settings themselves
            coerce_numbers_to_str=True,
        ),  # type: ignore[arg-type]
        **fields,
    )
    _models[cls] = model
    return model


@dataclass(frozen=True)
class SettingsCheck:
    """A driver's settings, checked: ``errors`` it would refuse (a bad value, a missing
    setting), ``ignored`` settings it doesn't have (a typo, or a note such as a hub port's
    ``label``), and ``given``: the settings it is opened with."""

    errors: list[str]
    ignored: list[str]
    given: dict[str, Any]


def check_settings(slot: str, name: str | None, settings: dict[str, Any]) -> SettingsCheck:
    """Check a driver's settings against its model. A driver not installed here passes (an
    agent may have it)."""
    cls = lookup(slot, name)
    given = dict(settings)
    if cls is None:
        return SettingsCheck([], [], given)
    model = settings_model(cls)
    if "serial" not in model.model_fields:
        given.pop("serial", None)  # a device's serial number goes only to drivers that take it
    ignored: list[str] = []
    if model.model_config.get("extra") == "forbid":
        ignored = sorted(k for k in given if k not in model.model_fields)
        for k in ignored:
            given.pop(k)
    try:
        model.model_validate(given)
    except ValidationError as e:
        errors = [
            f"{'.'.join(str(p) for p in err['loc']) or 'settings'}: {err['msg']}"
            for err in e.errors()
        ]
        return SettingsCheck(errors, ignored, given)
    return SettingsCheck([], ignored, given)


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
    checked = check_settings(slot, name, settings)
    if checked.errors:
        raise DriverError(
            f"{slot} driver {name!r}: " + "; ".join(checked.errors), code="bad_config"
        )
    if checked.ignored:
        log.info("%s driver %s ignores settings %s", slot, name, ", ".join(checked.ignored))
    kwargs = dict(checked.given)
    params = inspect.signature(cls).parameters
    if "serial" in params and serial and "serial" not in kwargs:
        kwargs["serial"] = serial
    if "exec_" in params:
        kwargs["exec_"] = exec_
    if "log_path" in params:
        kwargs["log_path"] = log_path
    takes_any = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    if "actions" in params or takes_any:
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
