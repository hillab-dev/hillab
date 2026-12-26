"""How long the coordinator waits for an operation on an agent's board.

The board's own limits decide: its flash driver's ``timeout``, its ``boot`` settings and its
canary's. The driver on the agent gives up at those and says what went wrong, so whoever waits
for it, on the other end of the link or in a proxy between, has to wait longer: giving up first
reports a slow write as a lost agent.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from hillab.util.timefmt import parse_duration

if TYPE_CHECKING:
    from hillab.station.inventory import Device, Station

OP_S = 900.0  # an operation whose driver has no longer limit of its own
CANARY_S = 600.0  # a canary's power cycles and teardown, and a flash by a driver with no `timeout`
LEASE_S = 120.0
TEARDOWN_S = 180.0
HOP_S = 100.0  # how much longer than its caller a proxy waits
# A caller tells the proxies between it and the agent how long it waits, in seconds. Without it
# they take OP_S.
WAIT_HEADER = "Hillab-Wait"
MAX_WAIT_S = 24 * 3600.0  # the header comes from test code: no wait is longer than this


# a flash driver's own limits, and how many times one flash can take each: `recovery` counts an
# image's size or checks it after the write, under the same `timeout`
_FLASH_LIMITS = ("timeout", "device_timeout", "start_timeout", "link_timeout")
_TWICE = frozenset({("recovery", "timeout")})


def flash_timeout(device: Device) -> float:
    """The longest the flash driver's own limits let a flash take: the device's settings, else
    the driver's defaults; 0 for a driver without any."""
    if device.flash is None:
        return 0.0
    from hillab.station.drivers import registry

    name = device.flash.driver
    cls = registry.lookup("flash", name)
    # without the class: a plug-in's driver, which the agent has and this machine doesn't
    fields = registry.settings_model(cls).model_fields if cls is not None else {}
    total = 0.0
    for limit in _FLASH_LIMITS:
        value = device.flash.settings.get(limit)
        if value is None and limit in fields:
            value = fields[limit].default
        try:
            s = parse_duration(value) if value is not None else 0.0
        except (TypeError, ValueError, AttributeError):
            s = 0.0  # the driver itself refuses it
        total += s * (2 if (name, limit) in _TWICE else 1)
    return total


def port_wait(*devices: Device) -> float:
    """What devices' own ``port_timeout`` adds: the usual one is in the constants above."""
    return sum(2 * parse_duration(d.port_timeout) for d in devices if d.port_timeout is not None)


def lease_wait(station: Station) -> float:
    """For opening a lease: the agent powers the boards on and opens their consoles."""
    return LEASE_S + port_wait(*station.devices)


def teardown_wait(station: Station) -> float:
    return TEARDOWN_S + port_wait(*station.devices)


def flash_wait(device: Device) -> float:
    """For a flash operation: the write, and the way to the bootloader for a driver that writes
    through it."""
    from hillab.station.linux import BOOTLOADER_FLASH, boot_limits

    wait = OP_S + flash_timeout(device) + port_wait(device)
    if device.flash is not None and device.flash.driver in BOOTLOADER_FLASH:
        wait += boot_limits(device.boot)[0]
    return wait


def canary_wait(station: Station) -> float:
    """For the station's canary: its flash, then its boot to a shell (a Linux board) or its
    banner."""
    from hillab.station.linux import BOOTLOADER_FLASH, boot_limits

    try:
        device = station.device("dut")
    except KeyError:
        return CANARY_S
    wait = CANARY_S + flash_timeout(device) + port_wait(*station.devices)
    if device.flash is not None and device.flash.driver in BOOTLOADER_FLASH:
        return wait + sum(boot_limits(device.boot))
    return wait + (parse_duration(station.canary.timeout) if station.canary else 0.0)


def proxy_wait(header: str | None) -> float:
    """How long a proxy waits for the agent: a little longer than its caller, so that the
    caller's own limit comes first."""
    try:
        wait = float(header) if header else OP_S
    except ValueError:
        wait = OP_S
    if not math.isfinite(wait) or wait <= 0:
        wait = OP_S
    return min(max(wait, OP_S), MAX_WAIT_S) + HOP_S
