"""ESP-IDF apps in Espressif's QEMU: the ``qemu`` provider's route for the ESP32, ESP32-C3 and
ESP32-S3.

The chips are only in Espressif's own QEMU (``idf_tools.py install qemu-xtensa qemu-riscv32``),
which has the same program names as the ordinary one, so ``find_qemu`` asks each it finds which
chips it has. What a board has on it, QEMU takes as files: the flash, put together here from the
images ``flasher_args.json`` names, and the eFuses, blank but for the chip's revision. The
command line is ESP-IDF v6.1's own (``idf.py qemu``, ``tools/idf_py_actions/qemu_ext.py``).
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from hillab.build import eim
from hillab.placement import Requirement
from hillab.station.drivers.base import DriverError, FlashImage
from hillab.util import hostos
from hillab.util.tools import which


@dataclass(frozen=True)
class Chip:
    program: str
    package: str  # its name for idf_tools.py
    args: tuple[str, ...]
    efuse_size: int
    efuses: dict[int, int]  # the bytes that aren't zero: the chip's revision


CHIPS: dict[str, Chip] = {
    # revision 3.0
    "esp32": Chip(
        "qemu-system-xtensa", "qemu-xtensa", ("-M", "esp32", "-m", "4M"), 124, {0x0D: 0x80, 0x16: 0x10}
    ),
    # revision 0.3: ESP-IDF's bootloader refuses an older one by default
    "esp32c3": Chip("qemu-system-riscv32", "qemu-riscv32", ("-M", "esp32c3"), 1024, {0x26: 0x0C}),
    "esp32s3": Chip(
        "qemu-system-xtensa", "qemu-xtensa", ("-M", "esp32s3", "-m", "32M"), 1024, {0x26: 0x0C}
    ),
}  # fmt: skip

TOOL = "espressif-qemu-"  # a requirement's tool name for a chip: "espressif-qemu-esp32c3"
FLASH_SIZES_MB = (2, 4, 8, 16)  # what QEMU's flash models come in


def install_hint(chip: str) -> str:
    idf = "$env:IDF_PATH" if hostos.WINDOWS else "$IDF_PATH"
    return (
        f"install Espressif's QEMU: python {idf}/tools/idf_tools.py install "
        f"{CHIPS[chip].package} (another QEMU doesn't have the {chip})"
    )


def requirements(chip: str) -> list[Requirement]:
    return [Requirement("tool", TOOL + chip, "qemu", hint=install_hint(chip))]


def _version_key(p: Path) -> list[int]:
    return [int(x) for x in re.findall(r"\d+", p.parents[2].name)]


def find_qemu(chip: str) -> str | None:
    """A QEMU with ``chip``: ``HILLAB_QEMU_BIN``, the one on PATH, or the newest in ESP-IDF's
    tools directory (``IDF_TOOLS_PATH``, ``~/.espressif``, or where Espressif's installer put the
    tools), where it's only on PATH after ``export.sh``."""
    c = CHIPS[chip]
    program = c.program + (".exe" if hostos.WINDOWS else "")
    tools = {
        Path(os.environ.get("IDF_TOOLS_PATH") or Path.home() / ".espressif") / "tools",
        *(i.tools for i in eim.installed()),
    }
    installed = sorted(
        (p for t in tools for p in t.glob(f"{c.package}/*/qemu/bin/{program}")),
        key=_version_key,
        reverse=True,
    )
    for candidate in (os.environ.get("HILLAB_QEMU_BIN"), which(c.program), *map(str, installed)):
        if candidate and chip in _machines(candidate, _mtime(candidate)):
            return candidate
    return None


def _mtime(path: str) -> int:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


@functools.lru_cache(maxsize=32)
def _machines(qemu: str, mtime: int) -> frozenset[str]:
    """The machines this QEMU emulates. ``mtime``: a replaced one is asked again."""
    try:
        out = subprocess.run(
            [qemu, "-machine", "help"], capture_output=True, text=True, timeout=30, check=False
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return frozenset()
    return frozenset(line.split()[0] for line in out.splitlines() if line.strip())


def lay_out(image: FlashImage, chip: str, into: Path) -> list[str]:
    """Write the board's flash and eFuses for ``image`` under ``into``; returns QEMU's argv."""
    from hillab.station.drivers.esptool import flash_layout

    layout = flash_layout(image)
    if layout is None:
        raise DriverError(
            f"no flasher_args.json in the artifact: QEMU's {chip} boots an ESP-IDF build",
            code="sim_setup_failed",
        )
    built_for, settings, images = layout
    if built_for and built_for != chip:
        raise DriverError(
            f"the image is for {built_for} but this node is an {chip}", code="sim_setup_failed"
        )
    qemu = find_qemu(chip)
    if qemu is None:
        raise DriverError(
            f"no QEMU with the {chip} here: {install_hint(chip)}", code="tool_missing"
        )
    into.mkdir(parents=True, exist_ok=True)
    flash, efuse = into / "flash.bin", into / "efuse.bin"
    _write_flash(flash, _flash_bytes(settings.get("flash_size", "")), images)
    c = CHIPS[chip]
    fuses = bytearray(c.efuse_size)
    for at, value in c.efuses.items():
        fuses[at] = value
    efuse.write_bytes(fuses)
    argv = [
        qemu,
        *c.args,
        "-drive",
        f"file={_escaped(flash)},if=mtd,format=raw",
        "-drive",
        f"file={_escaped(efuse)},if=none,format=raw,id=efuse",
        "-global",
        f"driver=nvram.{chip}.efuse,property=drive,value=efuse",
        # as ESP-IDF does: the emulator can be slow enough to trip them
        "-global",
        f"driver=timer.{chip}.timg,property=wdt_disable,value=true",
    ]
    if _octal_psram(image):
        argv += ["-global", "driver=ssi_psram,property=is_octal,value=true"]
    return [*argv, "-nic", "user,model=open_eth", "-nographic", "-serial", "mon:stdio"]


def _escaped(path: Path) -> str:
    return str(path).replace(",", ",,")  # QEMU's own separator, in a file name


def _flash_bytes(size: str) -> int:
    m = re.fullmatch(r"(\d+)MB", size)
    if m is None or int(m.group(1)) not in FLASH_SIZES_MB:
        raise DriverError(
            f"the build's flash size is {size or 'not set'}; QEMU has "
            f"{', '.join(map(str, FLASH_SIZES_MB))} MB (CONFIG_ESPTOOLPY_FLASHSIZE)",
            code="sim_setup_failed",
        )
    return int(m.group(1)) << 20


def _write_flash(path: Path, size: int, images: list[tuple[str, Path]]) -> None:
    """An erased flash (all ones) with each image at its offset."""
    data = bytearray(b"\xff" * size)
    for offset, file in images:
        at, content = int(offset, 0), file.read_bytes()
        if at + len(content) > size:
            raise DriverError(
                f"{file.name} at {offset} doesn't fit the build's {size >> 20} MB flash",
                code="sim_setup_failed",
            )
        data[at : at + len(content)] = content
    path.write_bytes(data)


def _octal_psram(image: FlashImage) -> bool:
    config = image.files.get("sdkconfig")
    return config is not None and bool(
        re.search(r"^CONFIG_SPIRAM_MODE_OCT=y", config.read_text(encoding="utf-8"), re.M)
    )
