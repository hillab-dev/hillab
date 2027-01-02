"""The ``Station`` handle a test receives: nodes by role, each with typed drivers.

Local mode (POC) calls drivers in-process; the remote agent (Phase 2a) will implement the same
interface over HTTP.
"""

from __future__ import annotations

import contextlib
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hillab.station import ports, probes
from hillab.station.drivers import instrument_role, make, make_instrument
from hillab.station.drivers.base import ActionLog, Console, DriverError, FlashImage
from hillab.station.inventory import Boot, Device, Station
from hillab.util.timefmt import parse_duration

# a board's console port, back after its power: `port_timeout` in the inventory sets both
PORT_TIMEOUT_S = 15.0
WIRING_PORT_TIMEOUT_S = 30.0  # `lab check`'s wiring check: a slow board isn't a swapped cable


def _is_rtt(console: Any) -> bool:
    """Whether it reads through the board's debug probe."""
    return getattr(console, "probe_serial", None) is not None or hasattr(console, "attached")


def _powered_ports(node: Node) -> list[str]:
    """The local serial ports that come and go with the board's power, the default console's
    first. (A power driver's ``powers_console: false`` is for its caller to look at.)"""
    found = [
        getattr(c, "port", None)
        for name, c in node.consoles.drivers().items()
        if name not in node._own_supply
    ]
    return [p for p in found if p and ports.is_local(p)]


class _ConsoleAwarePower:
    """Wraps a power driver so the console survives intentional power cycles.

    On USB-powered boards (ESP32 DevKitC, ...) the USB-serial bridge loses power with the board,
    so its port disappears. The console lets go of the port before power goes off and reattaches
    once the port is back, instead of reporting the board as gone.
    """

    # An RTT console reads through the board's probe, which loses power with it: the console
    # lets go of the probe first (SEGGER's J-Link library crashed the process when a J-Link
    # vanished while it was being opened) and takes it back once it has enumerated again.
    PROBE_SETTLE_S = 3.0

    def __init__(self, power: Any, node: Node):
        self._power = power
        self._node = node
        self.name = getattr(power, "name", "power")
        # the consoles let go of since power went off, each with its USB device then (macOS)
        self._before: dict[int, str | None] = {}

    def __getattr__(self, item: str) -> Any:
        return getattr(self._power, item)

    def _affected(self) -> list[Any]:
        """The consoles whose port or probe goes away with the board's power."""
        out = []
        for name, c in self._node.consoles.drivers().items():
            if name in self._node._own_supply or not hasattr(c, "pause"):
                continue
            if _is_rtt(c):
                out.append(c)  # its probe goes when the board's power does
            elif ports.is_local(getattr(c, "port", "")) and getattr(
                self._power, "powers_console", True
            ):
                out.append(c)  # else its port stays while the board is off: keep reading it
        return out

    def _release(self) -> None:
        affected = self._affected()
        with probes.letting_go(affected):
            self._let_go(affected)

    def _let_go(self, affected: list[Any]) -> None:
        self._before = {}
        for c in affected:
            if _is_rtt(c):  # let go of the probe
                if c.is_open and not getattr(c, "paused", False):
                    c.pause()
                    c.paused = True
                continue
            self._before[id(c)] = ports.usb_identity(c.port)
            if c.is_open and c._serial is not None:
                c.pause()

    def _reattach(self) -> None:
        import time

        rtt = []
        deadline = time.monotonic() + (self._node.port_timeout_s or PORT_TIMEOUT_S)
        for c in self._affected():
            if _is_rtt(c):
                if c.is_open and getattr(c, "paused", False):
                    rtt.append(c)
            elif c.is_open and c._serial is None:
                self._reattach_port(c, deadline)
        if rtt:  # the probe is enumerating again
            time.sleep(self.PROBE_SETTLE_S)
        for c in rtt:
            c.paused = False
            c.resume()

    def _reattach_port(self, c: Any, deadline: float) -> None:
        import time

        before = self._before.get(id(c))
        while True:
            # on macOS the old device stays listed until the new one replaces it: wait for that
            if ports.present(c.port) and (
                before is None or ports.usb_identity(c.port) not in (before, None)
            ):
                try:
                    time.sleep(0.3)  # let udev finish with the new port
                    c.resume()
                    return
                except DriverError:
                    pass
            if time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        err = _port_not_enumerating(self._power, c.port, "did not come back after power on")
        c._set_gone(err)
        raise err

    def on(self) -> None:
        self._power.on()
        self._reattach()

    def off(self) -> None:
        self._release()
        self._power.off()

    def cycle(self) -> None:
        self._release()
        self._power.cycle()
        self._reattach()


class Consoles(Mapping[str, Console]):
    """A node's consoles by name (decision 0045), the default first: ``dut.consoles["m7"]``,
    opened on first use. A device whose inventory has one ``console:`` has it as ``console``."""

    def __init__(self, node: Any):
        self._node = node

    def drivers(self) -> dict[str, Any]:
        """Every console by name, opened or not."""
        n = self._node
        first = {} if n._console is None else {n._console_name: n._console}
        return {**first, **n._others}

    def opened(self) -> list[Any]:
        return [c for c in self.drivers().values() if c.is_open]

    def __getitem__(self, name: str) -> Console:
        drivers = self.drivers()
        if name not in drivers:
            raise DriverError(
                f"node {self._node.role!r} has no console {name!r} "
                f"(it has: {', '.join(drivers) or 'none'})",
                code="no_console",
            )
        if not drivers[name].is_open:
            drivers[name].open()
        return drivers[name]

    def __contains__(self, name: object) -> bool:
        return name in self.drivers()

    def __iter__(self) -> Iterator[str]:
        return iter(self.drivers())

    def __len__(self) -> int:
        return len(self.drivers())


def console_log(default: Path | None, name: str | None) -> Path | None:
    """A named console's log beside the default's: ``console-dut.m7.log``."""
    if default is None or name is None:
        return default
    return default.with_name(f"{default.stem}.{name}{default.suffix}")


class Node:
    """One device (or simulated instance) addressed by role."""

    # The image this node's topology role runs (set by the runner; None without a build).
    image: FlashImage | None = None

    def __init__(
        self,
        role: str,
        target: str | None,
        labels: dict[str, str],
        power: Any,
        flash_driver: Any,
        console: Console | None,
        actions: ActionLog,
        allow_protection_writes: bool = False,
        gpio: Any = None,
        meter: Any = None,
        instruments: dict[str, Any] | None = None,
        boot: Boot | None = None,
        port_timeout_s: float | None = None,
        consoles: dict[str, Console] | None = None,
        console_name: str = "console",
        own_supply: Collection[str] = (),
    ):
        # ``console`` is the default one, called ``console_name``; ``consoles`` are the others.
        # ``own_supply``: those whose port stays while the board's power is off
        self._console_name = console_name
        self._others: dict[str, Console] = dict(consoles or {})
        self._own_supply = frozenset(own_supply)
        self.role = role
        self.port_timeout_s = port_timeout_s  # None: the usual ones
        self._gpio = gpio
        # The station's instruments wired to this device, by id (decision 0021); its meter is
        # the first of kind meter, or ``meter`` when one is given alone.
        self.instruments: dict[str, Any] = dict(instruments or {})
        self._meter = meter if meter is not None else _first_meter(self.instruments)
        self.allow_protection_writes = allow_protection_writes
        self.target = target
        self.labels = labels
        has_power = power is not None and getattr(power, "name", "none") != "none"
        self.power: Any = _ConsoleAwarePower(power, self) if has_power else power
        self._flash = flash_driver
        from hillab.station.linux import BOOTLOADER_FLASH

        # a Linux board whose boot starts in a bootloader (station/linux.py); QEMU's doesn't
        self.bootloader = getattr(flash_driver, "name", None) in BOOTLOADER_FLASH
        self.boot = boot  # how it boots, where that isn't the usual
        if hasattr(flash_driver, "bind"):
            flash_driver.bind(self)  # drivers that reach the bootloader through the console
        self._console = console
        self.actions = actions
        self._dut_id: str | None = None

    @property
    def console(self) -> Console:
        if self._console is None:
            raise DriverError(f"node {self.role!r} has no console", code="no_console")
        if not self._console.is_open:  # opened lazily on first use
            self._console.open()
        return self._console

    @property
    def has_console(self) -> bool:
        return self._console is not None

    @property
    def consoles(self) -> Consoles:
        """Every console by name, ``console`` included (decision 0045)."""
        return Consoles(self)

    @property
    def meter(self) -> Any:
        """The meter instrument wired to this device (``station/drivers/meter.py``)."""
        if self._meter is None:
            raise DriverError(f"node {self.role!r} has no meter", code="no_meter")
        return self._meter

    @property
    def gpio(self) -> Any:
        """Bench-host lines wired to this device (``station/drivers/gpio.py``)."""
        if self._gpio is None:
            raise DriverError(f"node {self.role!r} has no gpio", code="no_gpio")
        return self._gpio

    def _shares_port(self, console: Any = None) -> bool:
        """True when the flash tool and the console (the default one, if none is given) use the
        same serial port (e.g. ESP32 + esptool), or the same debug probe (an RTT console: one
        program opens a probe at a time)."""

        console = self._console if console is None else console
        probe = getattr(console, "probe_serial", None)
        if probe is not None:
            fs = getattr(self._flash, "serial", None) or getattr(self._flash, "probe", None)
            # probe-rs's `probe` is VID:PID:serial; J-Link serials may be zero-padded
            fs = str(fs).rsplit(":", 1)[-1] if fs else None
            return fs is not None and fs.lstrip("0").lower() == str(probe).lstrip("0").lower()
        fp = getattr(self._flash, "port", None)
        cp = getattr(console, "port", None)
        if not fp or not cp:
            return False
        return ports.same(fp, cp)

    def _sharing(self) -> list[Any]:
        """The open consoles that use the flash tool's port or probe."""
        return [c for c in self.consoles.opened() if self._shares_port(c)]

    @contextlib.contextmanager
    def _port_handover(self) -> Iterator[None]:
        """Lend a shared port or probe to the flash tool, then take it back."""
        lent: list[Any] = []
        try:
            sharing = self._sharing()
            with probes.letting_go(sharing):
                for con in sharing:
                    if hasattr(con, "pause"):
                        lent.append(con)
                        con.pause()
            yield
        finally:
            failed: BaseException | None = None
            for con in lent:  # every one, whatever happened to the one before
                try:
                    con.resume()
                except DriverError as e:
                    failed = failed or e
            if failed is not None:
                raise failed

    def flash(self, image: FlashImage) -> None:
        from hillab.station.guard import guard

        guard(image, allow=self.allow_protection_writes, where=f"node {self.role!r}")
        for con in self.consoles.opened():
            con.mark()  # expect() after flashing only sees new output
        sharing = self._sharing()
        if sharing and hasattr(self._flash, "after"):
            self._flash.after = "no_reset"
        with self._port_handover():
            self._flash.flash(image)
        for con in sharing:
            if hasattr(con, "pulse_reset"):
                con.pulse_reset()
                break

    def erase(self) -> None:
        with self._port_handover():
            self._flash.erase()

    def network_host(self) -> str:
        """The board's address on this host's link to it (Linux boards, decision 0012)."""
        if not hasattr(self._flash, "ssh_host"):
            raise DriverError(
                f"node {self.role!r} has no network link to its board (its flash driver "
                f"{getattr(self._flash, 'name', '?')!r} doesn't give one)",
                code="bad_config",
            )
        try:
            return self._flash.ssh_host()
        except DriverError as e:
            # the booted image's link, not the recovery Linux's (same wait, other step)
            if e.code != "recovery_timeout":
                raise
            raise DriverError(str(e), code="network_setup_failed", detail=e.detail) from e

    def boot_to_shell(self) -> float:
        """Power on a Linux node and boot it to a root shell on its console: through U-Boot on
        a board, straight to the kernel in QEMU (``station/linux.py``). Write its image first
        (``flash``). Returns the seconds to the shell; raises ``BootFailed`` naming the step."""
        from hillab.station.linux import BootSequence

        return BootSequence.of(self).to_shell().total_s

    @property
    def shell(self) -> Any:
        """Commands and files on a Linux node: over a driver's own transport, SSH or the
        console (``station/shell.py``)."""
        if getattr(self, "_shell", None) is None:
            from hillab.station.shell import NodeShell

            self._shell = NodeShell(self)
        return self._shell

    def oeqa(
        self, export: Path, suites: list[str], timeout: float, workdir: Path | None = None
    ) -> dict[str, Any]:
        """Yocto's exported runtime tests (``testexport.tar.gz``) against this board, run on
        this host (``station/oetest.py``)."""
        import tempfile

        from hillab.station.oetest import run_oe_test

        host = self.network_host()
        with self.actions.track("oetest", "run", " ".join(suites)):
            if workdir is not None:
                return run_oe_test(export, host, suites, timeout, workdir).to_wire()
            with tempfile.TemporaryDirectory(prefix="hl-oetest-") as d:
                return run_oe_test(export, host, suites, timeout, Path(d)).to_wire()

    def reset(self) -> None:
        for con in self.consoles.opened():
            con.mark()
        for con in self._sharing():
            if hasattr(con, "pulse_reset"):
                con.pulse_reset()
                return
        with self._port_handover():  # a debug probe an RTT console has open
            self._flash.reset()

    @property
    def dut_id(self) -> str | None:
        if self._dut_id is None:
            try:
                with self._port_handover():
                    self._dut_id = self._flash.device_id()
            except DriverError:
                return None
        return self._dut_id

    def close(self) -> None:
        consoles = self.consoles.drivers().values()
        with probes.letting_go(consoles):
            for con in consoles:
                con.close()
        if self._gpio is not None:
            self._gpio.close()
        for inst in {id(i): i for i in (self._meter, *self.instruments.values())}.values():
            if inst is not None and hasattr(inst, "close"):
                inst.close()

    def self_check(self) -> list[tuple[str, bool, str]]:
        out = []
        instruments = [(i, d) for i, d in self.instruments.items() if d is not self._meter]
        for cap, drv in (
            ("power", self.power),
            ("flash", self._flash),
            *(
                (name if name == "console" else f"consoles.{name}", con)
                for name, con in self.consoles.drivers().items()
            ),
            ("gpio", self._gpio),
            ("meter", self._meter),
            *instruments,
        ):
            if drv is None:
                continue
            check = getattr(drv, "self_check", None)
            if check is None:
                continue
            try:
                for ok, msg in check():
                    out.append((cap, ok, msg))
            except Exception as e:  # a self-check must never crash `lab check`
                out.append((cap, False, f"self-check error: {e}"))
        return out


def _first_meter(instruments: dict[str, Any]) -> Any:
    for inst in instruments.values():
        if getattr(inst, "slot", None) == "meter":
            return inst
    return None


@dataclass
class StationHandle:
    """What ``t.station`` is. ``dut`` is the node with role ``dut``, or the only node."""

    id: str
    nodes: dict[str, Node]
    actions: ActionLog
    station: Station | None = None
    attachments: Path | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def dut(self) -> Node:
        if "dut" in self.nodes:
            return self.nodes["dut"]
        if len(self.nodes) == 1:
            return next(iter(self.nodes.values()))
        raise KeyError("this station has several nodes and none has role 'dut'; use node(role)")

    def node(self, role: str) -> Node:
        try:
            return self.nodes[role]
        except KeyError:
            raise KeyError(f"no node with role {role!r}; roles: {', '.join(self.nodes)}") from None

    def bind_roles(self, roles: list[str]) -> None:
        """Address the nodes by the test's topology roles. A one-node topology takes the
        station's only device whatever its inventory role (``dut`` usually)."""
        if len(roles) == 1 and len(self.nodes) == 1 and roles[0] not in self.nodes:
            # Re-keyed only: node.role stays the inventory role, which drivers and agents use.
            self.nodes = {roles[0]: next(iter(self.nodes.values()))}

    def close(self) -> None:
        for n in self.nodes.values():
            n.close()


class MultiStationHandle(StationHandle):
    """One node per topology role, each a device on its own leased station (M4)."""

    def __init__(self, parts: dict[str, tuple[StationHandle, str]], actions: ActionLog):
        nodes = {role: h.nodes[dev_role] for role, (h, dev_role) in parts.items()}
        super().__init__(
            id=" + ".join(h.id for h, _ in parts.values()), nodes=nodes, actions=actions
        )
        self.parts = [h for h, _ in parts.values()]

    def close(self) -> None:
        for h in self.parts:
            h.close()


def open_stations(
    stations: dict[str, tuple[Station, Device]],
    attachments: Path | None = None,
) -> StationHandle:
    """Open each role's device on its station and address them by role."""
    actions = ActionLog(path=attachments / "driver-actions.log" if attachments else None)
    parts: dict[str, tuple[StationHandle, str]] = {}
    try:
        for role, (station, device) in stations.items():
            h = open_station(
                station,
                attachments=attachments,
                actions=actions,
                roles={device.role: device},
                log_names={device.role: role},
            )
            parts[role] = (h, device.role)
    except BaseException:
        for h, _ in parts.values():
            h.close()
        raise
    return MultiStationHandle(parts, actions)


PLACEHOLDER = "CHANGE-ME"  # what `hillab init` writes when it finds no board


def placeholders(station: Station) -> list[str]:
    """The inventory settings of ``station`` still holding `hillab init`'s placeholder."""
    found: list[str] = []

    def walk(value: Any, at: str) -> None:
        if isinstance(value, str) and PLACEHOLDER in value:
            found.append(at)
        elif isinstance(value, dict):
            for k, v in value.items():
                walk(v, f"{at}.{k}" if at else str(k))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                walk(v, f"{at}[{i}]")

    for d in station.devices:
        walk(d.model_dump(exclude_none=True), d.role)
    return found


def open_station(
    station: Station,
    attachments: Path | None = None,
    actions: ActionLog | None = None,
    roles: dict[str, Device] | None = None,
    open_consoles: bool = True,
    log_names: dict[str, str] | None = None,
) -> StationHandle:
    """Build a handle with drivers for every device on ``station`` (or the chosen ``roles``).
    ``log_names`` names a device's console log after another role (a topology's)."""
    if left := placeholders(station):
        # `hillab init`'s template, not filled in: the inventory's fault, not the board's
        raise DriverError(
            f"station {station.id}: {', '.join(left)} still {PLACEHOLDER} in the inventory: "
            "fill in the board's identifiers (bench guide, 'Find the identifiers')",
            code="bad_config",
        )
    if station.agent is not None:  # served by `hillab agent` on another host (D20)
        from hillab.remote.client import open_remote_station

        return open_remote_station(
            station, attachments, actions, roles, open_consoles, log_names=log_names
        )
    actions = actions or ActionLog(path=attachments / "driver-actions.log" if attachments else None)
    nodes: dict[str, Node] = {}
    instruments: dict[str, dict[str, Any]] = {}  # role -> id -> driver
    meters: dict[str, Any] = {}  # role -> its first instrument of kind meter (the inventory says)
    for inst in station.instruments:
        role = instrument_role(station, inst)
        drv = instruments.setdefault(role, {})[inst.id] = make_instrument(inst, actions)
        if inst.kind == "meter":
            meters.setdefault(role, drv)
    for role, device in (roles or {d.role: d for d in station.devices}).items():
        log_role = (log_names or {}).get(role, role)
        log = attachments / f"console-{log_role}.log" if attachments else None
        consoles = {
            name: con
            for i, (name, cfg) in enumerate(device.named_consoles().items())
            if (
                con := make(
                    "console", cfg, device, actions, log_path=console_log(log, name if i else None)
                )
            )
            is not None
        }
        default = next(iter(consoles), "console")
        nodes[role] = Node(
            role=role,
            target=device.target,
            labels=station.device_labels(device),
            power=make("power", device.power, device, actions),
            flash_driver=make("flash", device.flash, device, actions),
            console=consoles.pop(default, None),
            consoles=consoles,
            console_name=default,
            own_supply=[n for n, c in (device.consoles or {}).items() if not c.board_powered],
            actions=actions,
            allow_protection_writes=device.allow_protection_writes,
            gpio=make("gpio", device.gpio, device, actions),
            instruments=instruments.get(device.role),
            meter=meters.get(device.role),
            boot=device.boot,
            port_timeout_s=(
                None if device.port_timeout is None else parse_duration(device.port_timeout)
            ),
        )
    handle = StationHandle(
        id=station.qualified_id,
        nodes=nodes,
        actions=actions,
        station=station,
        attachments=attachments,
    )
    if open_consoles:
        try:
            # A station may have been left powered off (station teardown powers boards off). On
            # USB-powered boards the console port only exists while the board has power, so
            # switch it on and wait for the port before opening the console.
            for n in nodes.values():
                _power_up_for_console(n)
            # Consoles open before anything else so boot output after power-on or flash is captured.
            for n in nodes.values():
                for name in n.consoles:
                    n.consoles[name].open()
        except Exception:
            handle.close()
            raise
    return handle


def _port_not_enumerating(power: Any, port: str, what: str) -> DriverError:
    """The board's port never showed up after power on: switch the port off before failing.

    A device that fails USB enumeration (wedged USB-serial bridge, dead hub port) is retried by
    the kernel indefinitely while the port is powered, and those retries stall every other
    request to the same hub, so other stations' power commands time out too. Seen on the
    reference bench: one bad VL817 port made ``uhubctl on`` for healthy ports take 20-60 s.
    """
    from hillab.station.drivers.base import DeviceGone

    # the kernel's word that the hub port failed enumeration makes it the port's fault, not
    # the board's (decision 0039); without it, it could be either
    check = getattr(power, "enumeration_failed", None)
    equipment = None
    if check is not None:
        with contextlib.suppress(Exception):
            equipment = check()
    try:
        power.off()
        state = "the port is now powered off"
    except DriverError as e:
        state = f"powering the port off also failed: {e}"
    return DeviceGone(
        f"console port {port} {what} (USB enumeration failed or nothing attached); {state}",
        code="port_not_enumerating",
        equipment=equipment,
    )


def _power_up_for_console(node: Node, timeout: float | None = None) -> None:
    import time

    if not isinstance(node.power, _ConsoleAwarePower):
        return  # no power control
    node.power._power.on()
    waiting = _powered_ports(node)
    if not waiting:
        return
    deadline = time.monotonic() + (timeout or node.port_timeout_s or PORT_TIMEOUT_S)
    while missing := [p for p in waiting if not ports.present(p)]:
        if time.monotonic() > deadline:
            raise _port_not_enumerating(
                node.power._power, missing[0], "did not appear after power on"
            )
        time.sleep(0.2)
    time.sleep(0.3)  # let udev finish with the new port


def _check_wiring_by_identity(
    power: Any, port: str, what: str, before: str, back_s: float
) -> tuple[bool, str]:
    """macOS: the device stays listed while its port is off, so the proof is a new device
    (a new IORegistry id) after switching off and on (ports.usb_identity)."""
    import time

    power.off()
    time.sleep(max(1.0, float(getattr(power, "off_time", 0) or 0)))
    power.on()
    deadline = time.monotonic() + back_s
    while True:
        now = ports.usb_identity(port)
        if now not in (before, None) and ports.present(port):
            time.sleep(0.3)
            return (True, f"{what} switches this board (its USB device was replaced)")
        if time.monotonic() > deadline:
            if now == before:
                return (
                    False,
                    f"{port} is the same USB device after switching {what} off and on: that "
                    "switch powers another board (cables swapped after a move?), or this board "
                    "has another power source",
                )
            return (False, f"{port} did not come back after switching {what} on")
        time.sleep(0.2)


def check_power_wiring(node: Node, timeout: float = 10.0) -> tuple[bool, str] | None:
    """Does this node's power switch power *this* board? Off: its console port must go away;
    on: it must come back. None when it can't be told (no power control, a network console).

    Catches swapped cables after a bench is moved: the hub port still exists, but switches
    another board, and this board's port stays.
    """
    import time

    if not isinstance(node.power, _ConsoleAwarePower):
        return None
    port = next(iter(_powered_ports(node)), None)
    if port is None:
        return None
    power = node.power._power
    if not getattr(power, "powers_console", True):
        return None  # the console's port doesn't go away with the board's power
    where = getattr(power, "describe", None)
    what = where() if callable(where) else f"{getattr(power, 'name', 'power')}"
    back_s = node.port_timeout_s or WIRING_PORT_TIMEOUT_S
    before = ports.usb_identity(port)
    if before is not None:
        return _check_wiring_by_identity(power, port, str(what), before, back_s)
    power.off()
    deadline = time.monotonic() + timeout
    while ports.present(port):
        if time.monotonic() > deadline:
            power.on()
            return (
                False,
                f"{port} is still there after switching off {what}: that switch powers another "
                "board (cables swapped after a move?), or this board has another power source",
            )
        time.sleep(0.2)
    # Stay off as long as a power cycle would: on-board probes (the nRF DK's J-Link) switched
    # back on too soon can boot in the wrong mode and never enumerate.
    time.sleep(float(getattr(power, "off_time", 0) or 0))
    power.on()
    deadline = time.monotonic() + back_s
    while not ports.present(port):
        if time.monotonic() > deadline:
            return (False, f"{port} did not come back after switching {what} on")
        time.sleep(0.2)
    time.sleep(0.3)
    return (True, f"{what} switches this board (console port went away and came back)")
