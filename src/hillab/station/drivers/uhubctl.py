"""``uhubctl`` power driver: per-port USB power switching."""

from __future__ import annotations

import contextlib
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from hillab.placement import Requirement
from hillab.station.drivers.base import ActionLog, DriverError, EquipmentRef, Exec, default_exec

# libusb can't switch a hub port's power on Windows (decision 0038, D75)
WINDOWS_REFUSAL = (
    "uhubctl can't switch hub port power on Windows (libusb can't there): use power: none, "
    "or a network switch such as a Shelly plug"
)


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
        sysfs_root: str | Path = "/sys/bus/usb/devices",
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

    def _do(self, action: str) -> None:
        if sys.platform == "win32":
            raise DriverError(WINDOWS_REFUSAL, code="bad_config")
        with self.actions.track(self.name, action, f"hub {self.hub} port {self.port}"):
            res = self.exec(self._argv(action), 20)
            if res.returncode != 0:
                raise DriverError(
                    f"uhubctl {action} failed on hub {self.hub} port {self.port}: {res.output.strip()[-300:]}",
                    code="power_failed",
                )
            state = self._parse_state(res.output)
            want = {"on": True, "off": False}.get(action)
            if want is not None and state is not None and state != want:
                raise DriverError(
                    f"uhubctl reports hub {self.hub} port {self.port} still {'on' if state else 'off'}",
                    code="power_failed",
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
            raise DriverError(f"{e}; {state}", code=e.code, detail=e.detail) from e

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

    @staticmethod
    def requires(settings: dict | None = None) -> list[Requirement]:
        return [
            Requirement("access", "usb", "uhubctl"),
            Requirement("tool", "uhubctl", "uhubctl", hint="apt install uhubctl"),
        ]

    def requirements(self) -> list[Requirement]:
        return self.requires()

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
                hint = " (needs root or a udev rule for the hub, or sudo: true with passwordless sudo for uhubctl)"
            return [
                (False, f"uhubctl cannot see hub {self.hub}: {res.output.strip()[-200:]}{hint}")
            ]
        if self._parse_state(res.output) is None:
            return [(False, f"hub {self.hub} has no port {self.port}")]
        return [(True, f"power via uhubctl hub {self.hub} port {self.port}")]
