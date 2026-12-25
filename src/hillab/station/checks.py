"""An inventory's own check of a piece of shared equipment (decision 0039, issue #66): what no
driver can see, such as a power strip, a network switch or a hub without power switching.

A check belongs to the inventory of the host that runs it. The coordinator can ask for one by the
piece's id, and never sends or sees what it runs."""

from __future__ import annotations

import socket
import sys
from pathlib import Path

from hillab.station.drivers.base import DriverError, default_exec
from hillab.station.inventory import EquipmentCheck

LIMIT_S = 10.0  # a command's
ANSWER_S = 3  # ping's and tcp's

# (does it work, in words, what it's seen as): None in the first when that can't be told, and a
# new last one when the piece came back between two looks (a hub's USB address)
Result = tuple[bool | None, str, str | None]


def run(check: EquipmentCheck, folder: Path | None = None) -> Result:
    """Run it, switching nothing. ``folder``: the inventory file's, for a relative command."""
    if check.usb is not None:
        return _usb(check.usb)
    if check.ping is not None:
        return _ping(check.ping)
    if check.tcp is not None:
        return _tcp(check.tcp)
    return _command(check.command or [], folder)


def _usb(location: str) -> Result:
    from hillab.station.drivers import uhubctl

    seen = uhubctl.hub_seen(location, uhubctl.SYSFS_USB)
    if seen == "":
        return None, "this system can't list its USB devices by location", None
    if seen is None:
        return False, f"nothing on USB at {location}", None
    return True, f"on USB at {location}", seen


def _ping(host: str) -> Result:
    if sys.platform == "win32":
        argv = ["ping", "-n", "1", "-w", str(ANSWER_S * 1000), host]
    elif sys.platform == "darwin":
        argv = ["ping", "-c", "1", "-t", str(ANSWER_S), host]
    else:
        argv = ["ping", "-c", "1", "-W", str(ANSWER_S), host]
    try:
        res = default_exec(argv, LIMIT_S)
    except DriverError as e:
        if e.code == "tool_missing":
            return None, "ping isn't installed here", None
        return False, f"{host} doesn't answer a ping", None
    if "not permitted" in res.output:
        return None, "this user may not send pings", None
    ok = res.returncode == 0
    if ok and sys.platform == "win32" and ":" not in host:
        ok = "TTL=" in res.output  # it exits 0 for "Destination host unreachable" too
    return (
        (True, f"{host} answers a ping", "up")
        if ok
        else (
            False,
            f"{host} doesn't answer a ping",
            None,
        )
    )


def _tcp(address: str) -> Result:
    host, _, port = address.rpartition(":")
    try:
        with socket.create_connection((host.strip("[]"), int(port)), timeout=ANSWER_S):
            return True, f"{address} accepts connections", "up"
    except OSError as e:
        return False, f"{address} doesn't accept connections ({e.strerror or e})", None


def _command(command: list[str], folder: Path | None) -> Result:
    argv = list(command)
    if folder is not None and argv[0].startswith(("./", "../", ".\\", "..\\")):
        argv[0] = str((folder / argv[0]).resolve())
    try:
        res = default_exec(argv, LIMIT_S)
    except DriverError as e:  # its words would show the command
        if e.code == "tool_missing":
            return False, "its command wasn't found", None
        return False, f"its command took longer than {LIMIT_S:g} s", None
    except OSError as e:
        return False, f"its command can't be run ({e.strerror or 'not a program'})", None
    if res.returncode == 0:
        return True, "its command passed", "up"
    lines = [line.strip() for line in res.output.splitlines() if line.strip()]
    said = f": {lines[-1][:200]}" if lines else ""
    return False, f"its command exited {res.returncode}{said}", None
