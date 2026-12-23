"""Find connected boards for ``hillab init``: probes, console ports and switchable hub ports.

On Linux, every serial port under ``/dev/serial/by-id`` is traced through sysfs to its USB device,
to read the vendor, the probe serial number and the hub port it hangs off. On macOS and Windows
pyserial's port list says the same, and ports are named ``usb:<serial number>``. A hub port counts
as switchable only when ``uhubctl`` lists the hub with per-port power switching (``ppps``);
Windows has no ``uhubctl``.

What a USB device is (its board family) comes from the installed drivers' ``usb_ids``
(``registry.usb_ids``): the ESP32 bridges from esptool, the J-Link from west.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from hillab.station import ports
from hillab.util import hostos
from hillab.util.tools import which

SEGGER = "1366"

if TYPE_CHECKING:
    from hillab.station.drivers.registry import UsbId


@dataclass
class DetectedPort:
    by_id: str  # what the inventory calls it: /dev/serial/by-id/..., usb:<serial>, else a device
    vendor: str
    product: str
    serial: str | None  # USB serial number (the J-Link serial for nRF DKs)
    usb_path: str  # e.g. "1-1.2.4.3"
    family: str | None
    product_id: str = ""
    driver: str | None = None  # the driver that recognized it, ``slot.name``
    others: list[str] = field(default_factory=list)  # the same board's further serial ports
    probe: str | None = None  # a J-Link's own name for itself, where J-Link's tool is installed

    @property
    def hub(self) -> str | None:
        return self.usb_path.rsplit(".", 1)[0] if "." in self.usb_path else None

    @property
    def hub_port(self) -> str | None:
        return self.usb_path.rsplit(".", 1)[1] if "." in self.usb_path else None


@dataclass
class Detection:
    ports: list[DetectedPort] = field(default_factory=list)
    switchable_hubs: dict[str, str] = field(default_factory=dict)  # location -> "vid:pid"
    ports_off: list[tuple[str, str]] = field(default_factory=list)  # (hub, port) switched off
    unwritable_disable: dict[str, str] = field(default_factory=dict)  # hub -> vid:pid
    notes: list[str] = field(default_factory=list)


def _read(p: Path) -> str | None:
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _usb_device_dir(tty_device: Path) -> Path | None:
    """Walk up from a tty's sysfs device to the USB device (the dir holding ``idVendor``)."""
    for d in (tty_device, *tty_device.parents):
        if (d / "idVendor").exists():
            return d
    return None


def _installed_usb_ids() -> list[UsbId]:
    from hillab.station.drivers.registry import usb_ids

    return usb_ids()


def recognize(vendor: str, product: str, ids: list[UsbId]) -> UsbId | None:
    """The entry that names this device: one with its product id first, then one for any of
    its vendor's products; the first driver's (by slot, then name) when several do."""
    vendor, product = vendor.lower(), product.lower()
    exact = next((i for i in ids if i.vendor == vendor and i.product == product), None)
    return exact or next((i for i in ids if i.vendor == vendor and i.product is None), None)


def parse_uhubctl(output: str) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Hubs with per-port power switching ({location: vid:pid}) and the ports switched off.
    A USB 3 hub also lists as a USB 2 one; only the USB 2 half's ports count as off, since that
    is where boards with a serial port are."""
    hubs: dict[str, str] = {}
    off: list[tuple[str, str]] = []
    current: str | None = None
    usb3 = False
    for line in output.splitlines():
        m = re.match(r"Current status for hub (\S+) \[([0-9a-f]{4}:[0-9a-f]{4})[^\]]*\]", line)
        if m:
            current = m.group(1) if "ppps" in line else None
            usb3 = re.search(r", USB 3\.\d", line) is not None
            if current:
                hubs[current] = m.group(2)
            continue
        m = re.match(r"\s+Port (\d+): \w+ off\b", line)
        if m and current and not usb3:
            off.append((current, m.group(1)))
    return hubs, off


def find() -> Detection:
    """The boards connected to this machine, whatever it runs."""
    det = detect() if Path("/sys/class/tty").is_dir() else detect_listed()
    name_jlinks(det)
    return det


# What a ``usb:`` spec can hold and a YAML string needs no escape for
_PLAIN_SERIAL = re.compile(r"[\w.:+-]+", re.ASCII)


def detect_listed(
    listed: list[ports.PortInfo] | None = None,
    uhubctl_output: str | None = None,
    usb_ids: list[UsbId] | None = None,
) -> Detection:
    """Detection without sysfs (macOS, Windows), from pyserial's port list."""
    det = Detection()
    ids = _installed_usb_ids() if usb_ids is None else usb_ids
    if not hostos.WINDOWS:  # uhubctl can't switch a hub there
        if uhubctl_output is None:
            uhubctl_output = _run_uhubctl()
        if uhubctl_output is None:
            det.notes.append("uhubctl not found: no power switching (brew install uhubctl)")
        else:
            det.switchable_hubs, det.ports_off = parse_uhubctl(uhubctl_output)
    boards: dict[tuple[str, str], list[ports.PortInfo]] = {}
    for p in ports.without_tty_twins(ports.list_ports() if listed is None else listed):
        if p.vid is None:
            continue  # Bluetooth, a debug console, a motherboard's port
        # macOS "20-1.3.3"; Windows "1-7:x.0", the interface after the colon
        where = (p.location or "").partition(":")[0]
        boards.setdefault((where or p.device, p.serial_number or ""), []).append(p)
    serials = [serial.lower() for _, serial in boards]
    for (where, serial), found in sorted(boards.items()):
        first = found[0]
        vendor, product_id = f"{first.vid:04x}", f"{first.pid or 0:04x}"
        known = recognize(vendor, product_id, ids)
        if _PLAIN_SERIAL.fullmatch(serial) and serials.count(serial.lower()) == 1:
            spec = f"{ports.USB}{serial}"
            names = [spec] if len(found) == 1 else [f"{spec}#{i}" for i in range(len(found))]
        else:
            names = [p.device for p in found]
            if known and known.family:
                why = "another device has the same" if serial else "it has no"
                det.notes.append(
                    f"{names[0]} is named by its device: {why} USB serial number. The name can "
                    "change when it's plugged in elsewhere"
                )
        det.ports.append(
            DetectedPort(
                by_id=names[0],
                vendor=vendor,
                product=first.product or "",
                serial=serial or None,
                usb_path=where,
                family=known.family if known else None,
                product_id=product_id,
                driver=known.driver if known else None,
                others=names[1:],
            )
        )
    # macOS goes on listing a board whose hub port is off: that one was found
    seen = {(p.hub, p.hub_port) for p in det.ports}
    det.ports_off = [off for off in det.ports_off if off not in seen]
    return det


def detect(
    by_id_dir: Path = Path("/dev/serial/by-id"),
    sys_root: Path = Path("/sys"),
    uhubctl_output: str | None = None,
    usb_ids: list[UsbId] | None = None,
) -> Detection:
    """Detection on Linux. ``usb_ids``: what to recognize; by default every installed driver's."""
    det = Detection()
    ids = _installed_usb_ids() if usb_ids is None else usb_ids
    if uhubctl_output is None:
        uhubctl_output = _run_uhubctl()
    if uhubctl_output is None:
        det.notes.append("uhubctl not found: no power switching (apt install uhubctl)")
    else:
        det.switchable_hubs, off = parse_uhubctl(uhubctl_output)
        # USB 3 halves (bus 2) of a hub carry no USB 2 serial devices; only report USB 2 ports.
        det.ports_off = [(h, p) for h, p in off if not h.startswith("2-")]
    # Ports switched off through sysfs (how HIL Lab keeps a port off; readable by anyone, so
    # this works without uhubctl or its permissions).
    for f in sorted((sys_root / "bus" / "usb" / "devices").glob("*:1.0/*-port*/disable")):
        hub, _, port = f.parent.name.rpartition("-port")
        if _read(f) == "1" and not hub.startswith("2-") and (hub, port) not in det.ports_off:
            det.ports_off.append((hub, port))
    if not by_id_dir.is_dir():
        det.notes.append(f"{by_id_dir} doesn't exist: no USB serial ports found")
        return det
    for link in sorted(by_id_dir.iterdir()):
        tty = Path(os.path.realpath(link)).name
        dev = sys_root / "class" / "tty" / tty / "device"
        usb = _usb_device_dir(Path(os.path.realpath(dev))) if dev.exists() else None
        if usb is None:
            continue
        vendor = _read(usb / "idVendor") or ""
        product_id = _read(usb / "idProduct") or ""
        same = next((p for p in det.ports if p.usb_path == usb.name), None)
        if same is not None:  # one board with several serial ports, as an nRF5340 DK
            same.others.append(str(link))
            continue
        known = recognize(vendor, product_id, ids)
        det.ports.append(
            DetectedPort(
                by_id=str(link),
                vendor=vendor,
                product=_read(usb / "product") or "",
                serial=_read(usb / "serial"),
                usb_path=usb.name,
                family=known.family if known else None,
                product_id=product_id,
                driver=known.driver if known else None,
            )
        )
    for p in det.ports:
        if p.hub in det.switchable_hubs:
            disable = (
                sys_root
                / "bus"
                / "usb"
                / "devices"
                / f"{p.hub}:1.0"
                / f"{p.hub}-port{p.hub_port}"
                / "disable"
            )
            if disable.exists() and not os.access(disable, os.W_OK):
                det.unwritable_disable[p.hub] = det.switchable_hubs[p.hub]
    return det


def parse_jlinks(output: str) -> dict[str, str]:
    """{serial number without leading zeros: name} from J-Link Commander's ``ShowEmuList``."""
    return {
        m.group(1): m.group(2).strip()
        for m in re.finditer(r"Serial number: 0*(\d+), ProductName: ([^,\n]+)", output)
    }


def _run_jlink_list() -> str:
    """Lists the probes without opening them, so one that's in use is left in peace."""
    exe = which("JLinkExe")
    if exe is None:
        return ""
    try:
        return subprocess.run(
            [exe, "-NoGui", "1"],
            input="ShowEmuList USB\nexit\n",
            capture_output=True,
            text=True,
            errors="replace",
            timeout=15,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def name_jlinks(det: Detection, output: str | None = None) -> None:
    """Fill in ``probe`` for the J-Links found. They all have SEGGER's USB vendor id, whoever's
    board they're on; the name tells ("J-Link OB-K22-NordicSemi", "J-Link MCU-Link")."""
    jlinks = [p for p in det.ports if p.vendor.lower() == SEGGER and p.serial]
    if not jlinks:
        return
    names = parse_jlinks(_run_jlink_list() if output is None else output)
    for p in jlinks:
        p.probe = names.get((p.serial or "").lstrip("0"))


# On-board J-Links ("OB"), and other makers' probes that run J-Link firmware
_ON_BOARD = re.compile(r"\bOB\b|MCU-Link|LPC-?Link|OpenSDA|ST-?LINK|XMC", re.I)


def on_nordic_board(p: DetectedPort) -> bool | None:
    """Whether a J-Link is part of a Nordic board; None when nothing says (a stand-alone J-Link,
    or J-Link's tool isn't installed)."""
    if p.vendor.lower() != SEGGER or p.probe is None:
        return None
    if "nordic" in p.probe.lower():
        return True
    return False if _ON_BOARD.search(p.probe) else None


def _run_uhubctl() -> str | None:
    from hillab.station.drivers.uhubctl import uhubctl_path

    exe = uhubctl_path()
    if exe is None:
        return None
    try:
        return subprocess.run([exe], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None


def board_family(board: str) -> str:
    name = board.split("/")[0]
    if name.startswith("nrf"):
        return "nrf"
    if name.startswith("esp32"):
        return "esp32"
    return "other"


def esp_chip(board: str) -> str:
    m = re.match(r"(esp32(?:c2|c3|c5|c6|h2|p4|s2|s3)?)", board.split("/")[0])
    return m.group(1) if m else "esp32"


def udev_rule(hubs: dict[str, str], usb_ids: list[UsbId] | None = None) -> str:
    """The rule that lets the ``dialout`` group switch the hubs' ports (Linux re-powers a port
    switched off by uhubctl unless its sysfs ``disable`` file is written too), and open the
    USB devices installed drivers name by product (``usb_ids``, by default every installed
    driver's). An entry for any of a vendor's products gets no rule: that would open too much."""
    ids = _installed_usb_ids() if usb_ids is None else usb_ids
    vids = sorted({v.split(":")[0] for v in hubs.values()})
    pids = "|".join(sorted({v.split(":")[1] for v in hubs.values()}))
    lines = ["# /etc/udev/rules.d/52-hillab-uhubctl.rules"]
    for vid in vids:
        lines.append(
            f'SUBSYSTEM=="usb", DRIVER=="usb", ATTR{{idVendor}}=="{vid}", ATTR{{idProduct}}=="{pids}", MODE="0664", GROUP="dialout"'
        )
        lines.append(
            f'SUBSYSTEM=="usb", DRIVER=="hub", ATTRS{{idVendor}}=="{vid}", ATTRS{{idProduct}}=="{pids}", '
            'RUN+="/bin/sh -c \\"chown -f root:dialout $sys$devpath/*-port*/disable; chmod -f 660 $sys$devpath/*-port*/disable\\""'
        )
    devices: dict[tuple[str, str], list[str]] = {}
    for i in ids:
        if i.product is not None:
            devices.setdefault((i.vendor, i.product), []).append(i.driver)
    for (vid, pid), by in sorted(devices.items()):
        lines.append(f"# for {', '.join(dict.fromkeys(by))}")  # udev has no trailing comments
        lines.append(
            f'SUBSYSTEM=="usb", ATTR{{idVendor}}=="{vid}", ATTR{{idProduct}}=="{pid}", MODE="0660", GROUP="dialout"'
        )
    return "\n".join(lines)
