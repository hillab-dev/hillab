"""``west`` flash driver: wraps ``west flash`` runners (nrfutil, jlink, pyocd, openocd, ...).

With a build directory, flashes via ``west flash -d <dir> --hex-file <stored hex>`` so the bytes
flashed are the hashed bytes (decision D5). Without one (canary images), it calls the runner's
tool directly.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any

from hillab.placement import Requirement
from hillab.station.drivers._flashcommon import FLASH_TIMEOUT_S, Limit, ToolFlash
from hillab.station.drivers.base import (
    ActionLog,
    DriverError,
    Exec,
    FlashImage,
    NotSupported,
    default_exec,
)
from hillab.util.tools import tool, which

# Nordic FICR DEVICEID (two 32-bit words) on nRF52 series.
NRF_FICR_DEVICEID = "0x10000060"


DIRECT_RUNNERS = ("nrfutil", "jlink", "nrfjprog", "pyocd", "openocd")  # see _direct_program


# the program each west runner flashes with
RUNNER_TOOLS = {
    "nrfutil": "nrfutil",
    "jlink": "JLinkExe",
    "nrfjprog": "nrfjprog",
    "pyocd": "pyocd",
    "openocd": "openocd",
}


def no_rebuild(build_dir: Path) -> str:
    """``west flash``'s option not to build again, as the build's Zephyr spells it: 4.3 added
    ``--no-rebuild``, and 4.5 dropped ``--skip-rebuild``. A rebuild would fail here (the build
    directory has moved) or flash something other than the hashed bytes."""
    try:
        cache = (build_dir / "CMakeCache.txt").read_text(encoding="utf-8", errors="replace")
        m = re.search(r"^ZEPHYR_BASE:\w+=(.+)$", cache, re.M)
        base = m.group(1).strip() if m else os.environ["ZEPHYR_BASE"]
        script = Path(base) / "scripts" / "west_commands" / "run_common.py"
        old = "--skip-rebuild" in script.read_text(encoding="utf-8", errors="replace")
    except (OSError, KeyError):
        return "--no-rebuild"
    return "--skip-rebuild" if old else "--no-rebuild"


class WestFlash(ToolFlash):
    name = "west"
    slot = "flash"
    maturity = "proven"
    # The J-Link OB on Nordic's DKs, which `hillab init`'s nRF station flashes through west
    usb_ids = (("1366", None, "nrf"),)  # SEGGER (any product)

    def __init__(
        self,
        runner: str = "nrfutil",
        serial: str | None = None,
        actions: ActionLog | None = None,
        exec_: Exec = default_exec,
        extra_args: list[str] | None = None,
        device: str | None = None,
        timeout: Limit = FLASH_TIMEOUT_S,
    ):
        super().__init__(actions, exec_, timeout=timeout)
        self.runner = runner
        self.serial = serial
        self.extra_args = list(extra_args or [])
        self.device = device  # J-Link's name for the chip (runner jlink)

    def flash(self, image: FlashImage) -> None:
        hex_file = image.pick(".hex")
        # west needs the build directory; without west (an agent's host, typically) the runner's
        # own tool programs the .hex, as it does when there's no build directory
        if (
            image.build_dir is not None
            and image.build_dir.exists()
            and (hex_file is None or which("west") is not None)
        ):
            argv = [
                tool("west"),
                "flash",
                "-d",
                str(image.build_dir),
                no_rebuild(image.build_dir),
                "-r",
                self.runner,
            ]
            if self.serial:
                argv += ["--dev-id", self.serial]
            if hex_file is not None:
                argv += ["--hex-file", str(hex_file)]
            argv += self.extra_args
            self.run("flash", argv, "flash_failed")
            return
        if hex_file is None:
            raise DriverError("no .hex file to flash and no build directory", code="flash_failed")
        if self._commander:
            # loadfile erases the sectors it writes and verifies them
            self._jlink("flash", [f'loadfile "{hex_file}"', "r", "g"], "flash_failed")
            return
        self.run("flash", self._direct_program(str(hex_file)), "flash_failed")

    @property
    def _commander(self) -> bool:
        """Whether SEGGER's J-Link Commander does what ``west flash`` doesn't. It handles any
        chip it's told the name of; without one, nrfjprog does it, for Nordic's chips only."""
        return self.runner == "jlink" and self.device is not None

    def _jlink(self, action: str, commands: list[str], code: str, timeout: float | None = None):
        with tempfile.TemporaryDirectory(prefix="hillab-jlink-") as d:
            script = Path(d) / "commands.jlink"
            script.write_text("\n".join([*commands, "exit"]) + "\n", encoding="utf-8")
            argv = [tool("JLinkExe"), "-NoGui", "1", "-ExitOnError", "1"]
            if self.serial:
                argv += ["-USB", self.serial.lstrip("0")]
            argv += ["-device", str(self.device), "-if", "SWD", "-speed", "4000"]
            argv += ["-AutoConnect", "1", "-CommandFile", str(script)]
            self.run(action, argv, code, timeout=timeout)

    def _direct_program(self, hex_file: str) -> list[str]:
        if self.runner == "nrfutil":
            argv = [
                "nrfutil",
                "device",
                "program",
                "--firmware",
                hex_file,
                "--options",
                "chip_erase_mode=ERASE_RANGES_TOUCHED_BY_FIRMWARE,reset=RESET_SYSTEM",
            ]
            return argv + (["--serial-number", self.serial] if self.serial else [])
        if self.runner in ("jlink", "nrfjprog"):
            argv = ["nrfjprog", "--program", hex_file, "--sectorerase", "--verify", "--reset"]
            return argv + (["-s", self.serial] if self.serial else [])
        if self.runner == "pyocd":
            return ["pyocd", "flash", *(["-u", self.serial] if self.serial else []), hex_file]
        if self.runner == "openocd":
            return ["openocd", "-c", f"program {hex_file} verify reset exit"]
        raise NotSupported(f"west runner {self.runner!r} needs a build directory to flash")

    def erase(self) -> None:
        if self._commander:
            self._jlink("erase", ["erase"], "erase_failed")
            return
        if self.runner == "nrfutil":
            argv = ["nrfutil", "device", "erase", "--all"] + (
                ["--serial-number", self.serial] if self.serial else []
            )
        elif self.runner in ("jlink", "nrfjprog"):
            argv = ["nrfjprog", "--eraseall"] + (["-s", self.serial] if self.serial else [])
        elif self.runner == "pyocd":
            argv = ["pyocd", "erase", "--chip"] + (["-u", self.serial] if self.serial else [])
        else:
            raise NotSupported(f"erase is not supported for west runner {self.runner!r}")
        self.run("erase", argv, "erase_failed")

    def reset(self) -> None:
        if self._commander:
            self._jlink("reset", ["r", "g"], "reset_failed", timeout=30)
            return
        if self.runner == "nrfutil":
            argv = ["nrfutil", "device", "reset"] + (
                ["--serial-number", self.serial] if self.serial else []
            )
        elif self.runner in ("jlink", "nrfjprog"):
            argv = ["nrfjprog", "--reset"] + (["-s", self.serial] if self.serial else [])
        elif self.runner == "pyocd":
            argv = ["pyocd", "reset"] + (["-u", self.serial] if self.serial else [])
        else:
            raise NotSupported(f"reset is not supported for west runner {self.runner!r}")
        self.run("reset", argv, "reset_failed", timeout=30)

    def device_id(self) -> str | None:
        """Board-intrinsic ID (nRF FICR DEVICEID) when readable, else the probe serial."""
        argv = self._ficr_read_argv()
        if argv:
            try:
                out = self.run("device_id", argv, "device_id_failed", timeout=20)
            except DriverError:
                out = ""
            # Both tools print "0x10000060: 17AE454D 2A19D7DA ..." (the two DEVICEID words).
            m = re.search(
                rf"{NRF_FICR_DEVICEID}:\s+([0-9A-Fa-f]{{8}})\s+([0-9A-Fa-f]{{8}})", out, re.I
            )
            if m:
                return "ficr:" + (m.group(1) + m.group(2)).lower()
        return f"probe:{self.serial}" if self.serial else None

    def _ficr_read_argv(self) -> list[str] | None:
        """A command that reads the nRF FICR DEVICEID: ``nrfutil device`` (current tooling),
        else ``nrfjprog`` (deprecated by Nordic)."""
        if self.runner not in ("nrfutil", "jlink", "nrfjprog"):
            return None
        if which("nrfutil"):
            return [
                "nrfutil", "device", "read", "--address", NRF_FICR_DEVICEID, "--bytes", "8",
            ] + (["--serial-number", self.serial] if self.serial else [])  # fmt: skip
        if which("nrfjprog"):
            return ["nrfjprog", "--memrd", NRF_FICR_DEVICEID, "--n", "8"] + (
                ["-s", self.serial] if self.serial else []
            )
        return None

    @staticmethod
    def requires(settings: dict[str, Any]) -> list[Requirement]:
        """What flashing with this runner needs on the station's host (decision 0009)."""
        runner = settings.get("runner") or "nrfutil"
        reqs = [Requirement("access", "probe", f"west flash (runner {runner})")]
        if runner not in DIRECT_RUNNERS:
            reqs.append(Requirement("tool", "west", f"runner {runner}"))
        tool = RUNNER_TOOLS.get(runner)
        if tool:
            reqs.append(Requirement("tool", tool, f"runner {runner}"))
        return reqs

    def requirements(self) -> list[Requirement]:
        return self.requires({"runner": self.runner})

    def self_check(self) -> list[tuple[bool, str]]:
        found = which("west") is not None
        if found:
            checks = [(True, "west found")]
        elif self.runner in DIRECT_RUNNERS:
            checks = [(True, f"west not found: .hex images are flashed with runner {self.runner}")]
        else:
            checks = [(False, f"west is not on PATH (runner {self.runner} needs it)")]
        tool = RUNNER_TOOLS.get(self.runner)
        if tool:
            checks.append((which(tool) is not None, f"{tool} on PATH (runner {self.runner})"))
        if self.runner == "jlink" and not self.device and which("nrfjprog") is None:
            checks.append(
                (
                    False,
                    "can't reset the board: set the flash driver's `device` to J-Link's name for "
                    "the chip, such as nRF9160_xxAA",
                )
            )
        if not self.serial:
            checks.append(
                (False, "no probe 'serial' set on the device; flashing may pick the wrong board")
            )
        return checks
