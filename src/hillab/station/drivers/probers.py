"""``probe-rs`` flash driver: one driver for J-Link, CMSIS-DAP (DAPLink, MCU-Link), ST-Link and
the other probes probe-rs supports (decision 0028, D66).

Flashes with ``probe-rs download --verify`` (ELF, HEX, or BIN at ``base_address``), then resets
the chip. The probe is chosen by ``probe`` (``VID:PID[:serial]``) or, without it, by the
device's ``serial``, matched in ``probe-rs list``.
"""

from __future__ import annotations

import re
import sys

from hillab.placement import Requirement
from hillab.station.drivers._flashcommon import FLASH_TIMEOUT_S, Limit, ToolFlash
from hillab.station.drivers.base import (
    ActionLog,
    DeviceGone,
    DriverError,
    Exec,
    FlashImage,
    default_exec,
)
from hillab.util.tools import which

# `probe-rs list`: "[1]: J-Link -- 1366:1024:000683612121 (J-Link)"
_LIST_RX = re.compile(r"--\s+([0-9a-fA-F]{4}:[0-9a-fA-F]{4}(?:-\d+)?):(\S+)\s+\(")

# probe-rs's words for an image the chip can't take: the build's fault, not the bench's
BAD_IMAGE_PATTERNS = [
    r"no loadable segments",
    r"(address|segment) .* (is not|isn't) (in|inside|part of) (any|a) (flash|memory|nvm) region",
    r"no flash memory contains",
    r"failed to parse (the )?(elf|hex|image)",
    r"invalid (elf|hex) (file|image)",
]


def _same_serial(a: str, b: str) -> bool:
    """J-Link serials are listed zero-padded (000683612121) and written without (683612121)."""
    return a.lstrip("0").lower() == b.lstrip("0").lower()


class ProbeRsFlash(ToolFlash):
    name = "probe-rs"
    maturity = "proven"  # flashes the reference bench's nRF52840 and nRF5340 DKs
    slot = "flash"

    def __init__(
        self,
        chip: str,
        serial: str | None = None,
        probe: str | None = None,
        protocol: str = "swd",
        speed: int | None = None,
        connect_under_reset: bool = False,
        base_address: str | None = None,
        # unlock a protected chip by erasing all of it (nRF5340s lock themselves again on every
        # reset unless the firmware opens them): probe-rs refuses without it
        allow_erase_all: bool = False,
        timeout: Limit = FLASH_TIMEOUT_S,
        actions: ActionLog | None = None,
        exec_: Exec = default_exec,
    ):
        super().__init__(actions, exec_, timeout=timeout)
        self.chip = chip
        self.serial = serial
        self.probe = probe
        self.protocol = protocol
        self.speed = speed
        self.connect_under_reset = connect_under_reset
        self.base_address = base_address
        self.allow_erase_all = bool(allow_erase_all)

    # ------------------------------------------------------------------ probe

    def _selector(self) -> str | None:
        """``VID:PID:serial`` for probe-rs: ``probe`` as written, or found from ``serial``."""
        if self.probe:
            return self.probe
        if not self.serial:
            return None
        res = self.exec([self._tool(), "list"], 30)
        for m in _LIST_RX.finditer(res.output):
            if _same_serial(m.group(2), self.serial):
                vid_pid = m.group(1).split("-")[0]  # "1fc9:0143-0": the -0 is the USB interface
                return f"{vid_pid}:{m.group(2)}"
        raise DeviceGone(
            f"probe-rs: no probe with serial {self.serial} (probe-rs list)",
            detail=res.output.strip()[-2000:],
        )

    def _opts(self) -> list[str]:
        opts = ["--chip", self.chip, "--protocol", self.protocol, "--non-interactive"]
        if (sel := self._selector()) is not None:
            opts += ["--probe", sel]
        if self.speed:
            opts += ["--speed", str(self.speed)]
        if self.connect_under_reset:
            opts.append("--connect-under-reset")
        return opts

    def _write_opts(self) -> list[str]:
        """For download and erase: probe-rs unlocks a protected chip only when allowed."""
        return ["--allow-erase-all"] if self.allow_erase_all else []

    @staticmethod
    def _tool() -> str:
        return which("probe-rs") or "probe-rs"

    def _run(self, action: str, argv: list[str], code: str, timeout: float | None = None) -> str:
        try:
            return self.run(action, argv, code, timeout)
        except DeviceGone:
            raise
        except DriverError as e:
            locked = re.search(r"lacked the permission .*erase_all", e.detail or "", re.IGNORECASE)
            if locked and action == "reset":
                raise DriverError(
                    f"probe-rs reset: {self.chip} is protected (AP-Protect) and can't be reset "
                    "through the probe without erasing it: power-cycle it instead",
                    code=code,
                    detail=e.detail,
                ) from None
            if locked:
                raise DriverError(
                    f"probe-rs {action}: {self.chip} is protected (AP-Protect), and unlocking it "
                    "erases all of it: set `allow_erase_all: true` in the flash settings to let "
                    "it",
                    code=code,
                    detail=e.detail,
                ) from None
            if any(re.search(p, e.detail or "", re.IGNORECASE) for p in BAD_IMAGE_PATTERNS):
                raise DriverError(
                    f"probe-rs {action}: the image doesn't fit {self.chip}'s memory: "
                    "check the build's board",
                    code="bad_image",
                    detail=e.detail,
                ) from None
            raise

    # ------------------------------------------------------------------ flash slot

    def flash(self, image: FlashImage) -> None:
        f = image.pick(".elf", ".hex", ".bin")
        if f is None:
            raise DriverError("no .elf/.hex/.bin to flash", code="flash_failed")
        # --reset while probe-rs still holds the chip: an nRF5340 locks itself again on reset,
        # so a separate `probe-rs reset` couldn't reach it without erasing what was just written
        argv = [
            self._tool(),
            "download",
            *self._opts(),
            *self._write_opts(),
            "--verify",
            "--reset",
        ]
        if f.suffix == ".hex":  # probe-rs reads ELF unless told ("Unknown file magic")
            argv += ["--binary-format", "hex"]
        elif f.suffix == ".bin":
            if not self.base_address:
                raise DriverError(
                    "probe-rs: a .bin needs `base_address` in the flash settings",
                    code="bad_config",
                )
            argv += ["--binary-format", "bin", "--base-address", self.base_address]
        argv.append(str(f))
        self._run("flash", argv, "flash_failed")

    def erase(self) -> None:
        self._run(
            "erase", [self._tool(), "erase", *self._opts(), *self._write_opts()], "erase_failed"
        )

    def reset(self) -> None:
        self._run("reset", [self._tool(), "reset", *self._opts()], "reset_failed", timeout=30)

    def device_id(self) -> str | None:
        if self.serial:
            return f"probe:{self.serial}"
        if self.probe and self.probe.count(":") >= 2:
            return f"probe:{self.probe.split(':', 2)[2]}"
        return None

    # ------------------------------------------------------------------ checks

    @staticmethod
    def requires(settings: dict | None = None) -> list[Requirement]:
        return [
            Requirement("access", "probe", "probe-rs"),
            Requirement(
                "tool",
                "probe-rs",
                "probe-rs",
                hint="install probe-rs (https://probe.rs/docs/getting-started/installation/)",
            ),
        ]

    def requirements(self) -> list[Requirement]:
        return self.requires()

    def self_check(self) -> list[tuple[bool, str]]:
        ok = which("probe-rs") is not None
        checks = [
            (
                ok,
                "probe-rs on PATH"
                if ok
                else "probe-rs missing (https://probe.rs/docs/getting-started/installation/)",
            )
        ]
        if not ok:
            return checks
        if self.serial or self.probe:
            try:
                sel = self._selector()
                checks.append((True, f"probe {sel} visible to probe-rs"))
            except DeviceGone:
                hint = (
                    " (on Linux, a udev rule must let you open the probe: "
                    "https://probe.rs/docs/getting-started/probe-setup/)"
                    if sys.platform.startswith("linux")
                    else ""
                )
                checks.append((False, f"probe {self.serial} not visible to probe-rs{hint}"))
        res = self.exec([self._tool(), "chip", "info", self.chip], 30)
        known = res.returncode == 0
        checks.append(
            (known, f"probe-rs chip {self.chip}")
            if known
            else (False, f"probe-rs doesn't know chip {self.chip} (`probe-rs chip list`)")
        )
        return checks
