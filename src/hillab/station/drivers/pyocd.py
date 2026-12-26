"""``pyocd`` flash driver for CMSIS-DAP and other pyOCD-supported probes."""

from __future__ import annotations

import sys

from hillab.placement import Requirement
from hillab.station.drivers._flashcommon import FLASH_TIMEOUT_S, Limit, ToolFlash
from hillab.station.drivers.base import ActionLog, DriverError, Exec, FlashImage, default_exec
from hillab.util.install import extra_hint
from hillab.util.tools import which


class PyocdFlash(ToolFlash):
    name = "pyocd"
    slot = "flash"
    maturity = "proven"

    def __init__(
        self,
        target: str | None = None,
        serial: str | None = None,
        timeout: Limit = FLASH_TIMEOUT_S,
        actions: ActionLog | None = None,
        exec_: Exec = default_exec,
    ):
        super().__init__(actions, exec_, timeout=timeout)
        self.target = target
        self.serial = serial

    def _opts(self) -> list[str]:
        opts = []
        if self.serial:
            opts += ["-u", self.serial]
        if self.target:
            opts += ["-t", self.target]
        return opts

    def flash(self, image: FlashImage) -> None:
        f = image.pick(".hex", ".elf", ".bin")
        if f is None:
            raise DriverError("no .hex/.elf/.bin to flash", code="flash_failed")
        self.run("flash", ["pyocd", "flash", *self._opts(), str(f)], "flash_failed")

    def erase(self) -> None:
        self.run("erase", ["pyocd", "erase", "--chip", *self._opts()], "erase_failed")

    def reset(self) -> None:
        self.run("reset", ["pyocd", "reset", *self._opts()], "reset_failed", timeout=30)

    def device_id(self) -> str | None:
        return f"probe:{self.serial}" if self.serial else None

    @staticmethod
    def requires(settings: dict | None = None) -> list[Requirement]:
        return [
            Requirement("access", "probe", "pyocd"),
            Requirement("tool", "pyocd", "pyocd", hint="install HIL Lab with the pyocd extra"),
        ]

    def requirements(self) -> list[Requirement]:
        return self.requires()

    def self_check(self) -> list[tuple[bool, str]]:
        ok = which("pyocd") is not None
        checks = [
            (ok, "pyocd found" if ok else f"pyocd missing: the pyocd driver {extra_hint('pyocd')}")
        ]
        if not ok or not self.serial:
            return checks
        res = self.exec(["pyocd", "list", "--probes"], 30)
        if self.serial in res.output:
            checks.append((True, f"probe {self.serial} visible to pyocd"))
        else:
            hint = (
                " (on Linux, a udev rule must let you open the probe: see https://hillab.run/docs/bench-guide/#cmsis-dap-probes-pyocd-nxp-mcu-link-daplink)"
                if sys.platform.startswith("linux")
                else ""
            )
            checks.append((False, f"probe {self.serial} not visible to pyocd{hint}"))
        if self.target:
            res = self.exec(["pyocd", "list", "--targets"], 30)
            known = any(line.split()[:1] == [self.target] for line in res.output.splitlines())
            checks.append(
                (known, f"pyocd target {self.target}")
                if known
                else (
                    False,
                    f"pyocd doesn't know target {self.target} (pyocd pack install {self.target})",
                )
            )
        return checks
