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
HOP_S = 100.0  # how much longer than its caller a proxy waits
# A caller tells the proxies between it and the agent how long it waits, in seconds. Without it
# they take OP_S.
WAIT_HEADER = "Hillab-Wait"
MAX_WAIT_S = 24 * 3600.0  # the header comes from test code: no wait is longer than this


def flash_timeout(device: Device) -> float:
    """The flash driver's ``timeout``: the device's setting, else the driver's default; 0 for a
    driver without one."""
    if device.flash is None:
        return 0.0
    value = device.flash.settings.get("timeout")
    if value is None:
        from hillab.station.drivers import registry

        cls = registry.lookup("flash", device.flash.driver)
        if cls is None:  # a plug-in's driver, which the agent has and this machine doesn't
            return 0.0
        field = registry.settings_model(cls).model_fields.get("timeout")
        value = field.default if field is not None else None
    try:
        return parse_duration(value) if value is not None else 0.0
    except (TypeError, ValueError, AttributeError):
        return 0.0  # the driver itself refuses it


def flash_wait(device: Device) -> float:
    """For a flash operation: the write, and the way to the bootloader for a driver that writes
    through it."""
    from hillab.station.linux import BOOTLOADER_FLASH, boot_limits

    wait = OP_S + flash_timeout(device)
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
    wait = CANARY_S + flash_timeout(device)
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
