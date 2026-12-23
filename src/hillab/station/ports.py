"""Serial port specs: a path, a Windows ``COM`` port, a pyserial URL, or ``usb:<serial number>``
(any OS).

``/dev/serial/by-id`` names are Linux only. ``usb:000683612121`` names a port by its USB
device's serial number instead, and resolves to whatever the OS calls it right now
(``/dev/ttyACM0`` on Linux, ``/dev/cu.usbmodem0006836121211`` on macOS). A device with several
serial interfaces (an nRF5340 DK's J-Link has three) takes ``#<n>`` to pick one, counted from 0 in
interface order: ``usb:001050012345#1``.

Resolution asks pyserial's port list every time: the name can change when the device
re-enumerates after a power cycle, and an absent device is simply not listed.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from hillab.station.drivers.base import DriverError

USB = "usb:"
NETWORK = ("socket://", "rfc2217://", "loop://")
_SPEC = re.compile(r"^usb:(?P<serial>[^#\s]+)(?:#(?P<index>\d+))?$")
_COM = re.compile(r"^(?:\\\\\.\\)?(?P<name>COM\d+)$", re.IGNORECASE)  # COM5, \\.\COM10


@dataclass(frozen=True)
class PortInfo:
    device: str
    serial_number: str | None
    location: str | None = None
    interface: str | None = None
    vid: int | None = None  # None for a port that isn't on USB
    pid: int | None = None
    product: str | None = None


def _comports() -> list[PortInfo]:
    from serial.tools import list_ports

    return [
        PortInfo(
            p.device,
            p.serial_number,
            p.location,
            getattr(p, "interface", None),
            p.vid,
            p.pid,
            p.product or p.manufacturer,  # Windows gives only the second
        )
        for p in list_ports.comports()
    ]


# Tests replace this; production asks pyserial.
list_ports: Callable[[], Iterable[PortInfo]] = _comports


def is_usb(spec: str) -> bool:
    return spec.startswith(USB)


def is_network(spec: str) -> bool:
    return spec.startswith(NETWORK)


def is_com(spec: str) -> bool:
    """A Windows serial port: ``COM5`` (or ``\\\\.\\COM10``)."""
    return _COM.match(spec) is not None


def _com_name(spec: str) -> str:
    m = _COM.match(spec)
    assert m is not None
    return m["name"].upper()


def is_local(spec: str) -> bool:
    """A port on this host (a path, a COM port or a USB serial number), as opposed to a network
    console."""
    return spec.startswith("/") or is_usb(spec) or is_com(spec)


def parse(spec: str) -> tuple[str, int | None]:
    m = _SPEC.match(spec)
    if not m:
        raise DriverError(
            f"bad port {spec!r}: expected usb:<serial number> or usb:<serial number>#<n>",
            code="bad_config",
        )
    return m["serial"], int(m["index"]) if m["index"] is not None else None


def order(p: PortInfo) -> tuple[Any, ...]:
    # interface order: Linux locations end in ":1.<interface>"; macOS device names in a digit
    loc = p.location or ""
    tail = re.search(r"[:.](\d+)$", loc)
    digits = re.search(r"(\d+)$", p.device)
    return (int(tail[1]) if tail else 0, int(digits[1]) if digits else 0, p.device)


def without_tty_twins(found: Iterable[PortInfo]) -> list[PortInfo]:
    """In interface order, without macOS's ``tty.`` name of a port that also has a ``cu.`` one."""
    found = list(found)
    devices = {p.device for p in found}
    kept = [
        p
        for p in found
        if not (
            p.device.startswith("/dev/tty.")
            and p.device.replace("/dev/tty.", "/dev/cu.", 1) in devices
        )
    ]
    return sorted(kept, key=order)


def matches(spec: str) -> list[str]:
    """Every device for a ``usb:`` spec's serial number, in interface order (macOS ``cu.``
    names only: ``tty.`` ones block on open waiting for carrier)."""
    serial, _ = parse(spec)
    found = [p for p in list_ports() if (p.serial_number or "").lower() == serial.lower()]
    return [p.device for p in without_tty_twins(found)]


def _serial_of(spec: str) -> str | None:
    """The USB serial number behind a local port spec (a ``usb:`` spec, or a path pyserial lists)."""
    if is_usb(spec):
        return parse(spec)[0]
    if is_com(spec):
        name = _com_name(spec)
        return next((p.serial_number for p in list_ports() if p.device.upper() == name), None)
    if not spec.startswith("/"):
        return None
    real = os.path.realpath(spec)
    for p in list_ports():
        if p.device in (spec, real) and p.serial_number:
            return p.serial_number
    return None


def _ioreg_usb() -> str:
    import subprocess

    return subprocess.run(
        ["ioreg", "-p", "IOUSB", "-l", "-w0"], capture_output=True, text=True, timeout=10
    ).stdout


# Tests replace this; production asks ioreg (macOS).
ioreg_usb: Callable[[], str] = _ioreg_usb
_IOREG_ENTRY = re.compile(r"\+-o .*<class \w+, id (0x[0-9a-f]+)")
_IOREG_SERIAL = re.compile(r'"USB Serial Number" = "([^"]*)"')


def usb_identity(spec: str) -> str | None:
    """Which USB device answers for ``spec`` right now, as an id that changes when it
    re-enumerates: on macOS, its IORegistry entry id. None elsewhere (or when unknown).

    macOS keeps a device, and its ``/dev/cu.*``, while its hub port is switched off, and
    replaces it only when power comes back; so on macOS "the port went away" can't tell a power
    cycle happened, and "the port is there" can name the old device. A new id can. On Linux
    the device goes away with the power, and presence is enough.
    """
    import subprocess
    import sys

    if sys.platform != "darwin":
        return None
    serial = _serial_of(spec)
    if not serial:
        return None
    try:
        text = ioreg_usb()
    except (OSError, ValueError, subprocess.SubprocessError):  # no ioreg: no identity
        return None
    entry = None
    for line in text.splitlines():
        m = _IOREG_ENTRY.search(line)
        if m:
            entry = m[1]
            continue
        m = _IOREG_SERIAL.search(line)
        if m and m[1].lower() == serial.lower():
            return entry
    return None


def resolve(spec: str) -> str | None:
    """The device to open for ``spec`` now, or None if it isn't there."""
    if is_network(spec):
        return spec
    if is_com(spec):  # not a file: listed while the device is there
        name = _com_name(spec)
        return next((p.device for p in list_ports() if p.device.upper() == name), None)
    if not is_usb(spec):
        return spec if os.path.exists(spec) else None
    _, index = parse(spec)
    found = matches(spec)
    if not found:
        return None
    if index is None:
        if len(found) > 1:
            raise DriverError(
                f"{spec} has {len(found)} serial ports ({', '.join(found)}): "
                f"pick one with {spec}#0 .. #{len(found) - 1}",
                code="bad_config",
            )
        return found[0]
    return found[index] if index < len(found) else None


def present(spec: str) -> bool:
    try:
        return resolve(spec) is not None
    except DriverError:
        return True  # ambiguous, but there: the open reports it


def same(a: str, b: str) -> bool:
    """Do two specs name the same port right now?"""
    ra, rb = resolve_quiet(a), resolve_quiet(b)
    if ra is None or rb is None:
        return a == b
    if is_com(ra) or is_com(rb):
        return is_com(ra) and is_com(rb) and _com_name(ra) == _com_name(rb)
    return os.path.realpath(ra) == os.path.realpath(rb)


def resolve_quiet(spec: str) -> str | None:
    try:
        return resolve(spec)
    except DriverError:
        return None
