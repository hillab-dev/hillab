"""``uhubctl`` power driver: per-port USB power switching."""

from __future__ import annotations

import contextlib
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from hillab.placement import Requirement
from hillab.station.drivers.base import (
    ActionLog,
    DriverError,
    EquipmentRef,
    Exec,
    default_exec,
    killed_by,
    tool_killed,
)

# libusb can't switch a hub port's power on Windows (decision 0038, D75)
WINDOWS_REFUSAL = (
    "uhubctl can't switch hub port power on Windows (libusb can't there): use power: none, "
    "or a network switch such as a Shelly plug"
)


SYSFS_USB = "/sys/bus/usb/devices"


def uhubctl_path() -> str | None:
    """uhubctl, also where distros install it outside a normal user's PATH (Debian: /usr/sbin)."""
    if sys.platform == "win32":
        return None
    return shutil.which("uhubctl") or shutil.which(
        "uhubctl", path="/usr/local/sbin:/usr/sbin:/sbin"
    )


def _stamp_dir() -> Path:
    """Where ports' off times are kept (tests point it elsewhere)."""
    return Path(tempfile.gettempdir())


MAC_USB_S = 2.0  # one reading of the Mac's USB tree serves every hub asked about at once
_mac_lock = threading.Lock()
_mac_last: tuple[float, dict[str, str] | None] = (0.0, None)


def parse_ioreg(plist: bytes) -> dict[str, str]:
    """What ``ioreg -p IOUSB -l -a`` lists: each device's location as uhubctl names it
    (``20-1.3``: the bus, then the port at each hub on the way) with its session, a number
    macOS gives it anew every time it enumerates."""
    out: dict[str, str] = {}

    def walk(node: dict) -> None:
        location, session = node.get("locationID"), node.get("sessionID")
        if isinstance(location, int) and session is not None:
            path = f"{location & 0xFFFFFF:06x}".rstrip("0")  # one hex digit per hub
            if path:
                ports = ".".join(str(int(c, 16)) for c in path)
                out[f"{(location >> 24) & 0xFF}-{ports}"] = str(session)
        for child in node.get("IORegistryEntryChildren") or []:
            walk(child)

    tree = plistlib.loads(plist)
    for node in tree if isinstance(tree, list) else [tree]:
        walk(node)
    return out


def mac_usb() -> dict[str, str] | None:
    """This Mac's USB devices now, None when they can't be read (which says nothing about any
    hub)."""
    global _mac_last
    with _mac_lock:
        at, last = _mac_last
        if at and time.monotonic() - at < MAC_USB_S:
            return last
        try:
            res = subprocess.run(
                ["/usr/sbin/ioreg", "-p", "IOUSB", "-l", "-a"],
                capture_output=True,
                timeout=5,
                check=True,
            )
            found = parse_ioreg(res.stdout)
        except Exception:  # no ioreg, too slow, not a plist
            found = None
        _mac_last = (time.monotonic(), found)
        return found


def hub_seen(hub: str, sysfs_root: str | Path) -> str | None:
    """The hub's address while the system lists it (it changes when the hub enumerates again: a
    replug, a power cycle), None when it doesn't, "" where that can't be told."""
    root = Path(sysfs_root)
    if root.is_dir():
        try:
            bus = (root / hub / "busnum").read_text(encoding="utf-8").strip()
            dev = (root / hub / "devnum").read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return f"{bus}-{dev}"
    if sys.platform == "darwin" and str(sysfs_root) == SYSFS_USB:
        listed = mac_usb()
        return "" if listed is None else listed.get(hub)
    return ""


class UhubctlPower:
    name = "uhubctl"
    slot = "power"
    maturity = "proven"

    def __init__(
        self,
        hub: str,
        port: int | str,
        actions: ActionLog | None = None,
        exec_: Exec = default_exec,
        sudo: bool = False,
        off_time: float = 5.0,  # 2s left an nRF52840 DK's J-Link in the wrong mode in 4 of 8 cycles
        sysfs_root: str | Path = SYSFS_USB,
        # False when the console's USB-serial bridge has its own power (the FRDM-IMX93's debug
        # port): its port stays while the board is off, so it's never let go of and the boot's
        # first lines aren't missed
        powers_console: bool = True,
    ):
        self.powers_console = bool(powers_console)
        self.hub = str(hub)
        self.port = str(port)
        self.actions = actions or ActionLog()
        self.exec = exec_
        self.sudo = sudo
        self.off_time = float(off_time)
        self.sysfs_root = Path(sysfs_root)

    def _argv(self, action: str | None) -> list[str]:
        argv = [uhubctl_path() or "uhubctl", "-l", self.hub, "-p", self.port]
        if action:
            argv += ["-a", action]
        return (["sudo", "-n"] if self.sudo else []) + argv

    @property
    def _port_id(self) -> str:
        return f"hub-port:{self.hub}#{self.port}"

    def _gone_hub(self) -> str | None:
        """The topmost hub above this port that the system no longer lists (unplugged, or its
        own power lost): the fault is that hub's, not the port's. None where that can't be told."""
        gone = None
        hub = self.hub
        while hub and "-" in hub:
            if self.sysfs_root.is_dir():
                listed = (self.sysfs_root / hub).exists()
            else:
                listed = hub_seen(hub, self.sysfs_root) is not None
            if listed:
                break
            gone = hub
            hub = hub.rpartition(".")[0]
        return f"hub:{gone}" if gone else None

    def _do(self, action: str) -> None:
        if sys.platform == "win32":
            raise DriverError(WINDOWS_REFUSAL, code="bad_config")
        with self.actions.track(self.name, action, f"hub {self.hub} port {self.port}"):
            try:
                argv = self._argv(action)
                res = self.exec(argv, 20)
            except DriverError as e:
                if e.code != "tool_timeout":
                    raise
                # uhubctl waits on the hub: stuck there, the hub is (decision 0039)
                raise DriverError(
                    str(e), code="hub_stuck", equipment=self._gone_hub() or self._port_id
                ) from None
            if killed_by(argv, res.returncode) is not None:  # not the hub's doing
                raise tool_killed(f"uhubctl {action}", argv, res.returncode, res.output[-2000:])
            if res.returncode != 0:
                missing = "No compatible devices" in res.output
                raise DriverError(
                    f"uhubctl {action} failed on hub {self.hub} port {self.port}: {res.output.strip()[-300:]}",
                    code="hub_failed",
                    equipment=self._gone_hub() or (f"hub:{self.hub}" if missing else self._port_id),
                )
            state = self._parse_state(res.output)
            want = {"on": True, "off": False}.get(action)
            if want is not None and state is not None and state != want:
                raise DriverError(
                    f"uhubctl reports hub {self.hub} port {self.port} still {'on' if state else 'off'}",
                    code="hub_failed",
                    equipment=self._port_id,
                )

    def _parse_state(self, output: str) -> bool | None:
        # uhubctl prints "New status ..." followed by "  Port 3: 0000 off"
        rows = re.findall(rf"^\s*Port {re.escape(self.port)}:\s+\w+\s+(\w+)", output, re.MULTILINE)
        if not rows:
            return None
        return rows[-1] != "off"

    def _sysfs_disable(self) -> bool:
        """Linux: tell the kernel to stop using the port (the same file uhubctl writes; the
        bench udev rule makes it writable). Unlike uhubctl it doesn't need the hub to answer,
        so it works while the kernel is stuck retrying a device that won't enumerate."""
        path = self.sysfs_root / f"{self.hub}:1.0" / f"{self.hub}-port{self.port}" / "disable"
        if not path.exists():
            return False
        try:
            with self.actions.track(self.name, "sysfs_disable", str(path)):
                path.write_text("1", encoding="utf-8")
        except OSError:
            return False
        return True

    def _off_stamp(self) -> Path:
        """When this port last went off, for any process on this host (the agent, the daemon,
        a `hillab lab check`): a file's modification time."""
        safe = re.sub(r"[^\w.-]", "_", f"{self.hub}-{self.port}")
        return _stamp_dir() / f"hillab-uhubctl-{safe}.off"

    def _wait_off_time(self) -> None:
        """Keep the port off for ``off_time`` before power returns: back sooner, an nRF DK's
        J-Link sometimes enumerates as 1366:0101, with no serial port (seen on the bench with
        a second between one check's off and the next one's on)."""
        try:
            left = self.off_time - (time.time() - self._off_stamp().stat().st_mtime)
        except OSError:
            return
        if 0 < left <= self.off_time:
            with self.actions.track(self.name, "off_time", f"{left:.1f}s more off before on"):
                time.sleep(left)

    def on(self) -> None:
        self._wait_off_time()
        try:
            self._do("on")
        except DriverError as e:
            # A device that fails USB enumeration makes uhubctl hang (and, while the port stays
            # powered, every other request to this hub): switch the port back off.
            state = "the port is now off" if self._force_off() else "switching it off failed too"
            raise DriverError(
                f"{e}; {state}", code=e.code, detail=e.detail, equipment=e.equipment
            ) from e

    def _stamp_off(self) -> None:
        with contextlib.suppress(OSError):
            self._off_stamp().touch()

    def _force_off(self) -> bool:
        disabled = self._sysfs_disable()
        try:
            self._do("off")
            self._stamp_off()
            return True
        except DriverError:
            return disabled

    def off(self) -> None:
        self._sysfs_disable()  # first, so a port stuck in enumeration retries can't stall uhubctl
        self._do("off")
        self._stamp_off()

    def cycle(self) -> None:
        self.off()
        self.on()  # waits off_time

    def is_on(self) -> bool | None:
        res = self.exec(self._argv(None), 20)
        return self._parse_state(res.output) if res.returncode == 0 else None

    def describe(self) -> str:
        return f"hub {self.hub} port {self.port}"

    def enumeration_failed(self, since_s: float = 120.0) -> str | None:
        """Linux: the kernel log's word that this port failed USB enumeration lately
        (``usb 1-1.2-port2: unable to enumerate USB device``), as the equipment at fault;
        None when it says nothing or can't be read."""
        if not sys.platform.startswith("linux"):
            return None
        try:
            res = self.exec(
                ["journalctl", "-k", "--no-pager", "-q", "--since", f"-{int(since_s)}s"], 10
            )
        except DriverError:
            return None
        if res.returncode != 0:
            return None
        pat = rf"\busb {re.escape(self.hub)}-port{re.escape(self.port)}: (unable to enumerate|cannot enable|Cannot enable)"
        return self._port_id if re.search(pat, res.output) else None

    @staticmethod
    def requires(settings: dict | None = None) -> list[Requirement]:
        return [
            Requirement("access", "usb", "uhubctl"),
            Requirement(
                "tool",
                "uhubctl",
                "uhubctl",
                hint="apt install uhubctl, or on a Mac brew install uhubctl",
            ),
        ]

    def requirements(self) -> list[Requirement]:
        return self.requires()

    @staticmethod
    def equipment_check(piece_id: str, settings: dict | None = None) -> tuple[bool, str]:
        """Ask uhubctl for a hub's (or one port's) status, switching nothing (decision 0039)."""
        kind, _, address = piece_id.partition(":")
        if sys.platform == "win32":
            return False, WINDOWS_REFUSAL
        hub, _, port = address.partition("#")
        argv = [uhubctl_path() or "uhubctl", "-l", hub] + (
            ["-p", port] if kind == "hub-port" else []
        )
        if (settings or {}).get("sudo"):
            argv = ["sudo", "-n", *argv]
        try:
            res = default_exec(argv, 20)
        except DriverError as e:
            return False, str(e)
        if res.returncode != 0 or f"status for hub {hub} " not in res.output:
            return False, f"uhubctl doesn't see hub {hub}: {res.output.strip()[-200:]}"
        return True, f"uhubctl reads hub {hub}" + (f" port {port}" if port else "")

    @staticmethod
    def powered(settings: dict | None = None, sysfs_root: str | Path = SYSFS_USB) -> bool | None:
        """Is the port switched on, read without asking the hub: the kernel's ``disable`` file,
        which ``off`` sets first (None where there's no such file). A board whose port is off
        is meant to be off USB."""
        s = settings or {}
        hub, port = s.get("hub"), s.get("port")
        if hub is None or port is None:
            return None
        path = Path(sysfs_root) / f"{hub}:1.0" / f"{hub}-port{port}" / "disable"
        try:
            return path.read_text(encoding="utf-8").strip() == "0"
        except OSError:
            return None

    @staticmethod
    def equipment_seen(
        piece_id: str, settings: dict | None = None, sysfs_root: str | Path = SYSFS_USB
    ) -> str | None:
        """What the system says of a hub now (``hub_seen``), on Linux and macOS. A hub port is
        seen as its hub, so a port quarantined for a stuck hub comes back with it."""
        kind, _, hub = piece_id.partition(":")
        if kind == "hub-port":
            hub = hub.partition("#")[0]
        if kind not in ("hub", "hub-port") or not hub:
            return ""
        return hub_seen(hub, sysfs_root)

    @staticmethod
    def equipment(settings: dict | None = None) -> list[EquipmentRef]:
        """The port, its hub, and the hubs above it (decision 0039). A location names its
        parent: ``1-1.2.4`` is the hub on port 4 of ``1-1.2``."""
        settings = settings or {}
        hub, port = str(settings.get("hub") or ""), str(settings.get("port") or "")
        if not hub or not port:
            return []
        out = [EquipmentRef("hub-port", f"{hub}#{port}", behind=f"hub:{hub}")]
        while hub:
            parent, dot, n = hub.rpartition(".")
            above = f"hub-port:{parent}#{n}" if dot and "-" in parent else None
            out.append(EquipmentRef("hub", hub, behind=above))
            if above is None:
                break
            out.append(EquipmentRef("hub-port", f"{parent}#{n}", behind=f"hub:{parent}"))
            hub = parent
        return out

    def self_check(self) -> list[tuple[bool, str]]:
        if sys.platform == "win32":
            return [(False, WINDOWS_REFUSAL)]
        if uhubctl_path() is None:
            return [(False, "uhubctl is not installed")]
        res = self.exec(self._argv(None), 20)
        if res.returncode != 0 or "No compatible devices" in res.output:
            hint = ""
            if "ermission" in res.output or "No compatible devices" in res.output:
                hint = (
                    " (is the hub plugged in? `uhubctl` lists the hubs it can switch)"
                    if sys.platform == "darwin"  # needs no root there, and has no udev
                    else " (needs root or a udev rule for the hub, or sudo: true with passwordless sudo for uhubctl)"
                )
            return [
                (False, f"uhubctl cannot see hub {self.hub}: {res.output.strip()[-200:]}{hint}")
            ]
        if self._parse_state(res.output) is None:
            return [(False, f"hub {self.hub} has no port {self.port}")]
        return [(True, f"power via uhubctl hub {self.hub} port {self.port}")]
