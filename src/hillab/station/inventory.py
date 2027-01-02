"""Lab inventory: ``lab/stations.yaml`` (and any other ``*.yaml`` in the inventory directory)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from hillab.plan.selectors import Selector
from hillab.util.yamlio import LoadedYaml, YamlError, load_yaml

SCHEMA_VERSION = "1"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _labels(v: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, val in (v or {}).items():
        if isinstance(val, bool):
            out[k] = "true" if val else "false"
        else:
            out[k] = str(val)
    return out


class DriverConfig(_Model):
    """A driver name plus its settings, e.g. ``{driver: west, runner: nrfutil}``."""

    model_config = ConfigDict(extra="allow")
    driver: str

    @property
    def settings(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


class ConsoleConfig(DriverConfig):
    """One of a device's named consoles (decision 0045): a driver, its settings, and two of
    HIL Lab's own."""

    # the one that `dut.console`, the canary, the bootloader and the Linux shell use
    default: bool = False
    # false: its port stays while the board's power is off (an adapter with its own supply), so
    # it's read throughout
    board_powered: bool = True


# a console's name is part of a log's file name, a label and a stream's address
CONSOLE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


class Canary(_Model):
    image: str
    expect: str
    timeout: str | int = "30s"


class Forward(_Model):
    """What a lease's holder may forward to a device (``hillab lab forward``, decision 0022):
    these TCP ports, at ``address``. ``link`` (the default) is the board's address on the
    agent's own link to it (``network_host()``: the FRDM-IMX93's USB network); else an IP
    address the agent can reach."""

    address: str = "link"
    ports: list[int] = Field(min_length=1)

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        import ipaddress

        if v != "link":
            try:
                ipaddress.ip_address(v)
            except ValueError as e:
                raise ValueError(f"forward address: `link` or an IP address, not {v!r}") from e
        return v

    @field_validator("ports")
    @classmethod
    def _ports(cls, v: list[int]) -> list[int]:
        bad = [p for p in v if not 0 < p < 65536]
        if bad:
            raise ValueError(f"forward ports must be 1-65535 (got {bad})")
        return v


def _positive(v: str | int | None) -> str | int | None:
    from hillab.util.timefmt import parse_duration

    if v is not None and parse_duration(v) <= 0:
        raise ValueError("must be more than 0")
    return v


class Boot(_Model):
    """How a Linux board boots, where it differs from the usual (``station/linux.py``). Every
    field left out keeps its bootloader's default. The patterns are regular expressions."""

    bootloader: Literal["u-boot", "barebox"] = "u-boot"
    banner: str | None = None  # the bootloader's first line
    autoboot: str | None = None  # its countdown
    interrupt: str | None = Field(None, min_length=1)  # what to send to stop the countdown
    prompt: str | None = None  # its command prompt
    command: str | None = Field(None, min_length=1)  # boots the installed image from there
    login: str | None = None  # the image's login prompt
    bootloader_timeout: str | int | None = None
    prompt_timeout: str | int | None = None
    kernel_timeout: str | int | None = None
    login_timeout: str | int | None = None
    shell_timeout: str | int | None = None  # each step from the login prompt to a root shell

    @field_validator("banner", "autoboot", "prompt", "login")
    @classmethod
    def _pattern(cls, v: str | None) -> str | None:
        import re

        if v is None:
            return v
        try:
            # as the boot sequence uses it: inside a larger pattern
            empty = re.compile(f"(?P<want>{v})", re.M).search("")
        except re.error as e:
            raise ValueError(f"not a usable regular expression: {e}") from e
        if empty:
            raise ValueError("matches empty text, so it would match before the board prints it")
        return v

    @field_validator(
        "bootloader_timeout", "prompt_timeout", "kernel_timeout", "login_timeout", "shell_timeout"
    )
    @classmethod
    def _duration(cls, v: str | int | None) -> str | int | None:
        return _positive(v)


class Device(_Model):
    role: str = "dut"
    target: str
    serial: str | None = None
    # the debug probe's serial number, where it isn't the board's own (`serial`): what the flash
    # driver and an RTT console use unless their own settings name another
    probe: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    flash: DriverConfig | None = None
    console: DriverConfig | None = None
    consoles: dict[str, ConsoleConfig] | None = None  # several, by name, instead of `console`
    power: DriverConfig | None = None
    gpio: DriverConfig | None = None
    boot: Boot | None = None  # a Linux board's boot, where it isn't the usual U-Boot one
    forward: Forward | None = None  # none: every forward to it is refused
    # Let images write debug-lock / option-byte / eFuse settings (station/guard.py). Only for
    # boards the lab is willing to lose.
    allow_protection_writes: bool = False
    # how long its console's USB port may take to come back once its power is on
    port_timeout: str | int | None = None

    @field_validator("port_timeout")
    @classmethod
    def _port_timeout(cls, v: str | int | None) -> str | int | None:
        return _positive(v)

    @model_validator(mode="after")
    def _named_consoles(self) -> Device:
        named = self.consoles
        if named is None:
            return self
        if self.console is not None:
            raise ValueError("has both `console` and `consoles`: name them all in `consoles`")
        if not named:
            raise ValueError("`consoles` is empty")
        for name, cfg in named.items():
            if not CONSOLE_NAME.fullmatch(name):
                raise ValueError(
                    f"console name {name!r}: use up to 32 lower-case letters, digits, - and _"
                )
            if cfg.driver == "none":
                raise ValueError(f"console {name!r} has the driver `none`: leave it out")
        defaults = [name for name, cfg in named.items() if cfg.default]
        if len(defaults) != 1:
            raise ValueError(
                f"`consoles` needs `default: true` on exactly one (it's on "
                f"{' and '.join(defaults) or 'none'} of {', '.join(named)})"
            )
        if why := self._clash(named):
            raise ValueError(why)
        return self

    def _clash(self, named: dict[str, ConsoleConfig]) -> str | None:
        """Two consoles that can't be open at once, or None."""
        seen: dict[tuple[str, str], str] = {}
        sessions: dict[str, tuple[str, tuple[str, str]]] = {}
        for name, cfg in named.items():
            if cfg.driver == "rtt":
                s = cfg.settings
                if "target" not in s:
                    continue  # a lease holder's view, without settings; a file's is refused later
                probe = str(s.get("probe") or s.get("serial") or self.probe or self.serial or "")
                probe = probe.lstrip("0").lower()
                how = (str(s.get("target")), str(s.get("frequency")))
                first, other = sessions.setdefault(probe, (name, how))
                if other != how:  # they share the probe's one session
                    return (
                        f"consoles {first!r} and {name!r} use the same debug probe, so they need "
                        "the same `target` and `frequency`"
                    )
                key = ("debug probe and channel", f"{probe}/{s.get('channel', 0)}")
            elif isinstance(port := cfg.settings.get("port"), str):
                key = ("port", port)
            else:
                continue
            if key in seen:
                return f"consoles {seen[key]!r} and {name!r} use the same {key[0]}"
            seen[key] = name
        return None

    @property
    def default_console(self) -> DriverConfig | None:
        """The console that `dut.console` is: `console`, or the default of `consoles`."""
        if self.consoles is None:
            return self.console
        return next(c for c in self.consoles.values() if c.default)

    def named_consoles(self) -> dict[str, DriverConfig]:
        """Every console by name, the default first. A lone `console` is called ``console``."""
        if self.consoles is None:
            return {} if self.console is None else {"console": self.console}
        named = self.consoles
        return {n: named[n] for n in sorted(named, key=lambda n: not named[n].default)}

    def drivers(self) -> list[tuple[str, str, DriverConfig]]:
        """(where in the device, slot, driver and settings) of every driver it names."""
        from hillab.station.drivers.slots import DEVICE_SLOTS

        out: list[tuple[str, str, DriverConfig]] = []
        for slot in DEVICE_SLOTS:
            if slot == "console" and self.consoles is not None:
                out += [(f"consoles.{n}", slot, c) for n, c in self.consoles.items()]
            elif (cfg := getattr(self, slot)) is not None:
                out.append((slot, slot, cfg))
        return out

    @field_validator("labels", mode="before")
    @classmethod
    def _norm_labels(cls, v: dict[str, Any]) -> dict[str, str]:
        return _labels(v)


def device_chip(device: Device) -> str | None:
    """The device's chip: its ``chip`` label, else the esptool flash driver's ``chip`` setting."""
    if "chip" in device.labels:
        return device.labels["chip"]
    if device.flash is not None and device.flash.driver == "esptool":
        chip = device.flash.settings.get("chip")
        if chip and chip != "auto":
            return str(chip)
    return None


class Instrument(_Model):
    model_config = ConfigDict(extra="allow")
    id: str
    kind: str
    driver: str
    wired_to: str | None = None

    @field_validator("kind")
    @classmethod
    def _known_kind(cls, v: str) -> str:
        # What an instrument can be (``slots.TABLE``): a meter (``dut.meter``, ``measure``),
        # or any other bench instrument, reached by id as ``dut.instruments["id"]``. Imported
        # here: the drivers package imports this module.
        from hillab.station.drivers.slots import INSTRUMENT_KINDS

        if v not in INSTRUMENT_KINDS:
            raise ValueError(f"kind {v!r} is not one of {', '.join(INSTRUMENT_KINDS)}")
        return v


EQUIPMENT_ID = r"^[a-z][a-z0-9-]*:[^\s/]+$"


class EquipmentCheck(_Model):
    """How to tell whether a piece works, without switching anything. One of ``usb`` (a USB
    location, ``1-1.4``, on Linux or macOS), ``ping`` (a host), ``tcp`` (``host:port``) and
    ``command`` (a program and its arguments, run without a shell on the host that has the piece:
    exit status 0 means it works). ``every``: how often."""

    usb: str | None = Field(None, pattern=r"^\d+-\d+(\.\d+)*$")
    ping: str | None = Field(None, pattern=r"^[A-Za-z0-9:][A-Za-z0-9.:_-]*$")
    tcp: str | None = Field(
        None, pattern=r"^(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9][A-Za-z0-9._-]*):\d{1,5}$"
    )
    command: list[str] | None = Field(None, min_length=1)
    every: str | float = "30s"

    @field_validator("every")
    @classmethod
    def _every(cls, v: str | float) -> str | float:
        from hillab.util.timefmt import parse_duration

        if parse_duration(v) < 5:
            raise ValueError("at least 5s")
        return v

    @model_validator(mode="after")
    def _one(self) -> EquipmentCheck:
        if sum(x is not None for x in (self.usb, self.ping, self.tcp, self.command)) != 1:
            raise ValueError("needs exactly one of usb, ping, tcp and command")
        return self

    @property
    def kind(self) -> str:
        return next(k for k in ("usb", "ping", "tcp", "command") if getattr(self, k) is not None)


class EquipmentSpec(_Model):
    """Shared equipment named in an inventory file (decision 0039): a name and label for a piece
    a driver declares, or a piece no driver can see (a passive hub, a power strip). ``behind``:
    what it depends on; ``stations``: stations that depend on it beyond what their drivers say;
    ``check``: how to tell whether it works."""

    id: str = Field(pattern=EQUIPMENT_ID)
    name: str | None = None
    label: str | None = None
    behind: str | None = Field(None, pattern=EQUIPMENT_ID)
    stations: list[str] = Field(default_factory=list)
    check: EquipmentCheck | None = None
    _source: Path | None = PrivateAttr(default=None)  # its file: a relative command starts there


class AgentRef(_Model):
    """The ``hillab agent`` that serves a file's stations (written by the coordinator when an
    agent registers, under ``<home>/agents/``)."""

    name: str
    url: str
    key: str  # the agent's key; ``env:NAME`` reads it from the environment

    def resolved_key(self) -> str:
        import os

        if self.key.startswith("env:"):
            return os.environ.get(self.key[4:], "")
        return self.key


class Station(_Model):
    id: str
    host: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    canary: Canary | None = None
    devices: list[Device]
    instruments: list[Instrument] = Field(default_factory=list)
    # shared equipment it depends on that its drivers don't declare (decision 0039)
    equipment: list[str] = Field(default_factory=list)
    lab: str = ""  # filled from the file's ``lab``
    _source: Path | None = PrivateAttr(default=None)
    _agent: AgentRef | None = PrivateAttr(default=None)
    _lab_labels: dict[str, str] = PrivateAttr(default_factory=dict)  # from the config's `labs`

    @property
    def agent(self) -> AgentRef | None:
        """The remote agent serving this station, or None for a station on this host."""
        return self._agent

    def with_agent(self, ref: AgentRef) -> Station:
        """A copy reached through ``ref``: an agent, or a coordinator's station proxy with a
        lease's token (decision 0022)."""
        out = self.model_copy(deep=True)
        out._agent = ref
        out._source = self._source
        out._lab_labels = dict(self._lab_labels)
        return out

    @property
    def source_dir(self) -> Path:
        """Directory of the inventory file that declared this station (canary paths are relative)."""
        return self._source.parent if self._source else Path.cwd()

    @field_validator("labels", mode="before")
    @classmethod
    def _norm_labels(cls, v: dict[str, Any]) -> dict[str, str]:
        return _labels(v)

    @model_validator(mode="after")
    def _roles_unique(self) -> Station:
        roles = [d.role for d in self.devices]
        if len(set(roles)) != len(roles):
            raise ValueError(f"station {self.id}: duplicate device roles {roles}")
        if not self.devices:
            raise ValueError(f"station {self.id}: needs at least one device")
        return self

    @property
    def qualified_id(self) -> str:
        return f"{self.lab}/{self.id}" if self.lab else self.id

    def device(self, role: str = "dut") -> Device:
        for d in self.devices:
            if d.role == role:
                return d
        if role == "dut" and len(self.devices) == 1:
            return self.devices[0]
        raise KeyError(f"station {self.id} has no device with role {role!r}")

    def device_labels(self, device: Device) -> dict[str, str]:
        """Labels used for matching: the device's labels merged over the station's."""
        labels = {**self._lab_labels, **self.labels, **device.labels}
        if self.lab:
            labels.setdefault("lab", self.lab)  # `requires: { lab: guest-bench }` (decision 0014)
        labels.setdefault("target", device.target)
        chip = device_chip(device)
        if chip:
            labels.setdefault("chip", chip)  # ESP-IDF builds target a chip (Phase 2b D25)
        if (default := device.default_console) is not None:
            # `requires: { console: rtt }`: firmware whose console is RTT runs only where the
            # console reads RTT, and firmware on a UART only where it reads a serial port
            labels.setdefault("console", default.driver)
        for name, cfg in (device.consoles or {}).items():
            labels.setdefault(f"console.{name}", cfg.driver)  # `requires: { console.m7: serial }`
        if device.gpio is not None:
            labels.setdefault("gpio", "true")  # `requires: { gpio: true }`
        for inst in self.instruments:
            if inst.wired_to in (None, device.role):
                labels.setdefault(inst.kind, inst.id)
        return labels

    def runs(self, device: Device, target: str) -> bool:
        """Whether ``device`` can run a build for ``target``: a Zephyr board target that matches
        the device's, or a chip (an ESP-IDF build's target) equal to the device's ``chip``."""
        from hillab.plan.selectors import target_matches

        return target_matches(target, device.target) or (
            "/" not in target and self.device_labels(device).get("chip") == target
        )

    def matching_device(self, selector: Selector) -> Device | None:
        for d in self.devices:
            if selector.matches(self.device_labels(d)):
                return d
        return None


class InventoryFile(_Model):
    schema_version: Literal["1"] = "1"
    lab: str
    agent: AgentRef | None = None
    stations: list[Station] = Field(default_factory=list)
    equipment: list[EquipmentSpec] = Field(default_factory=list)


def apply_lab_labels(inventory: Inventory, labs: dict[str, dict[str, str]]) -> None:
    """Give each station its lab's labels from the coordinator's config (decision 0014), under
    its own and its devices'."""
    for s in inventory.stations:
        s._lab_labels = dict(labs.get(s.lab, {}))


class InventoryError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("\n".join(errors))


class Inventory(BaseModel):
    stations: list[Station] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    # settings a station's drivers don't have (decision 0021): shown by `lab check`
    warnings: list[str] = Field(default_factory=list)
    # shared equipment the files name (decision 0039); ``stations`` qualified with the lab
    equipment: list[EquipmentSpec] = Field(default_factory=list)

    def get(self, station_id: str) -> Station:
        for s in self.stations:
            if station_id in (s.id, s.qualified_id):
                return s
        raise KeyError(f"no station {station_id!r} in inventory")

    @classmethod
    def load_many(cls, paths: list[Path]) -> Inventory:
        inv = cls()
        for p in paths:
            part = cls.load(p)
            inv.stations += part.stations
            inv.sources += part.sources
            inv.warnings += part.warnings
            inv.equipment += part.equipment
        return inv

    @classmethod
    def load(cls, path: Path) -> Inventory:
        files = (
            sorted(path.glob("*.yaml")) + sorted(path.glob("*.yml")) if path.is_dir() else [path]
        )
        if not files:
            raise InventoryError([f"{path}: no inventory files (*.yaml)"])
        inv = cls()
        errors: list[str] = []
        for f in files:
            try:
                loaded = load_yaml(f)
            except YamlError as e:
                errors.append(str(e))
                continue
            errors.extend(str(e) for e in loaded.lint)
            try:
                parsed = InventoryFile.model_validate(loaded.data)
            except ValidationError as e:
                errors.extend(format_validation_error(e, loaded))
                continue
            for s in parsed.stations:
                s.lab = parsed.lab
                s._source = f
                s._agent = parsed.agent
                inv.stations.append(s)
            for e in parsed.equipment:
                e._source = f
                inv.equipment.append(
                    e.model_copy(
                        update={
                            "stations": [
                                f"{parsed.lab}/{x}" if "/" not in x else x for x in e.stations
                            ]
                        }
                    )
                )
            inv.sources.append(str(f))
        bad, inv.warnings = check_driver_settings(inv.stations)
        errors.extend(bad)
        ids = [s.qualified_id for s in inv.stations]
        dupes = {i for i in ids if ids.count(i) > 1}
        errors.extend(f"duplicate station id {d!r}" for d in sorted(dupes))
        for e in inv.equipment:
            errors.extend(f"equipment {e.id}: no station {x!r}" for x in e.stations if x not in ids)
        if errors:
            raise InventoryError(errors)
        return inv


def check_driver_settings(stations: list[Station]) -> tuple[list[str], list[str]]:
    """Drivers' settings checked against their drivers, for drivers installed here (decision
    0021): errors (a bad value, a missing setting) and warnings (settings a driver ignores)."""
    from hillab.station.drivers.registry import check_settings

    errors: list[str] = []
    warnings: list[str] = []

    def one(where: str, slot: str, driver: str, settings: dict[str, Any]) -> None:
        checked = check_settings(slot, driver, settings)
        errors.extend(f"{where} ({driver}): {msg}" for msg in checked.errors)
        warnings.extend(
            f"{where} ({driver}): {k!r} is not one of its settings; ignored"
            for k in checked.ignored
        )

    for st in stations:
        at = f"{st._source or 'inventory'}: station {st.id}"
        for d in st.devices:
            for where, slot, cfg in d.drivers():
                if cfg.driver != "none":
                    one(f"{at}: {d.role}.{where}", slot, cfg.driver, cfg.settings)
            if d.boot is not None:
                bad, unused = check_boot(d)
                errors.extend(f"{at}: {d.role}.boot: {msg}" for msg in bad)
                warnings.extend(f"{at}: {d.role}.boot: {msg}" for msg in unused)
        for inst in st.instruments:
            one(f"{at}: instrument {inst.id}", inst.kind, inst.driver, dict(inst.model_extra or {}))
    return errors, warnings


def check_boot(device: Device) -> tuple[list[str], list[str]]:
    """A device's ``boot`` settings against its flash driver: errors and warnings."""
    from hillab.station.linux import BOOTLOADER_FLASH

    flash = device.flash
    if flash is None or flash.driver not in BOOTLOADER_FLASH:
        return [], [
            f"not used: only boards flashed with {' or '.join(sorted(BOOTLOADER_FLASH))} "
            "boot through a bootloader"
        ]
    if device.boot is not None and device.boot.bootloader == "barebox":
        if flash.driver == "fastboot":
            return [
                "the fastboot flash driver's commands are U-Boot's; barebox needs `recovery`"
            ], []
        if not flash.settings.get("recovery_command"):
            return [
                "barebox needs `recovery_command` in the flash settings: the barebox command "
                "that starts the recovery Linux"
            ], []
    return [], []


def format_validation_error(err: ValidationError, loaded: LoadedYaml) -> list[str]:
    out = []
    for e in err.errors():
        loc = tuple(e["loc"])
        line = loaded.line_for(loc)
        path = ".".join(str(p) for p in loc) or "(top level)"
        where = f"{loaded.file}:{line}" if line else loaded.file
        out.append(f"{where}: {path}: {e['msg']}")
    return out
