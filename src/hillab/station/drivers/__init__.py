"""Opening a station's drivers from its inventory, through the registry (decision 0021)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hillab.station.drivers.base import ActionLog, Exec, default_exec
from hillab.station.inventory import Device, DriverConfig, Instrument, Station


def experimental_drivers(station: Station) -> list[str]:
    """One line per experimental driver the station uses, e.g. ``dut.flash: fastboot (...)``."""
    from hillab.station.drivers import registry

    def why(slot: str, driver: str | None) -> str | None:
        cls = registry.lookup(slot, driver)
        if cls is None or registry.maturity(cls) != "experimental":
            return None
        return getattr(cls, "experimental_because", "not yet proven on the reference bench")

    from hillab.station.drivers.slots import DEVICE_SLOTS

    out = []
    for d in station.devices:
        for kind in DEVICE_SLOTS:
            cfg = getattr(d, kind)
            if cfg is None:
                continue
            reason = why(kind, cfg.driver)
            if reason is not None:
                out.append(f"{d.role}.{kind}: {cfg.driver} is experimental ({reason})")
    for inst in station.instruments:
        reason = why(inst.kind, inst.driver)
        if reason is not None:
            out.append(f"{inst.id}: {inst.driver} is experimental ({reason})")
    return out


def make(
    slot: str,
    cfg: DriverConfig | None,
    device: Device,
    actions: ActionLog,
    *,
    exec_: Exec = default_exec,
    log_path: Path | None = None,
) -> Any:
    """Open a device's driver for ``slot`` from its inventory entry (decision 0021)."""
    from hillab.station.drivers import registry
    from hillab.station.drivers.slots import SLOTS

    # a device's slot with no driver: power and flash get the ``none`` driver (they are always
    # called); a console or gpio is simply absent
    if cfg is None or cfg.driver == "none":
        if not SLOTS[slot].always:
            return None
        return registry.make(slot, "none", {}, actions=actions)
    return registry.make(
        slot,
        cfg.driver,
        dict(cfg.settings),
        actions=actions,
        exec_=exec_,
        serial=device.serial,
        log_path=log_path,
    )


def make_instrument(inst: Instrument, actions: ActionLog) -> Any:
    """Open a station's instrument: its kind is the slot (``meter``, or ``instrument``)."""
    from hillab.station.drivers import registry

    return registry.make(inst.kind, inst.driver, dict(inst.model_extra or {}), actions=actions)


def flash_files(driver: str | None, files: dict[str, Any]) -> dict[str, Any]:
    """The image files a flash driver reads: what a remote station's agent needs uploaded.
    A driver says with a ``files(files)`` classmethod; one that doesn't reads every file."""
    from hillab.station.drivers import registry

    cls = registry.lookup("flash", driver)
    pick = getattr(cls, "files", None)
    return pick(files) if pick is not None else files


def instrument_role(station: Station, inst: Instrument) -> str:
    """The role of the device an instrument is wired to: ``wired_to``, else the dut (or the
    only device)."""
    return inst.wired_to or station.device().role


def station_requirements(station: Station) -> list[Any]:
    """What the station's drivers need from its host, from its configuration alone: nothing is
    opened (decision 0009)."""
    from hillab.placement import Requirement
    from hillab.station.drivers import registry

    def of(kind: str, driver: str | None, settings: dict[str, Any], who: str) -> list[Any]:
        if not driver or driver == "none":
            return []
        # the driver itself (decision 0021): a host without it doesn't serve the station
        out = [
            Requirement(
                "driver",
                f"{kind}.{driver}",
                by=f"{station.qualified_id} {who}",
                hint="install the package that provides it there (`hillab lab drivers`)",
            )
        ]
        requires = getattr(registry.lookup(kind, driver), "requires", None)
        return out + (requires(settings) if requires is not None else [])

    from hillab.station.drivers.slots import DEVICE_SLOTS

    out: list[Any] = []
    for d in station.devices:
        for kind in DEVICE_SLOTS:
            cfg = getattr(d, kind)
            if cfg is not None:
                out += of(kind, cfg.driver, dict(cfg.settings), f"{d.role}.{kind}")
    for inst in station.instruments:
        out += of(inst.kind, inst.driver, dict(inst.model_extra or {}), f"instrument {inst.id}")
    return list(dict.fromkeys(out))  # Requirement is frozen: duplicates go


def missing_on_agent(station: Station, profiles: dict[str, dict[str, Any]]) -> list[str]:
    """The drivers a remote station names that its agent's last profile doesn't list
    (decision 0021), as ``slot.name``. Empty for a local station, an agent with no profile yet,
    or one that reported no drivers (not known, so not held against it)."""
    from hillab import placement

    agent = station.agent
    if agent is None or agent.name not in profiles:
        return []
    place = placement.place_from_profile(f"agent {agent.name}", profiles[agent.name])
    needs = [r for r in station_requirements(station) if r.axis == "driver"]
    return [r.value for r in placement.fit(needs, place).unmet]
