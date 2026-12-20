"""Is a station's board on this host's USB bus? A cheap check, nothing opened.

A board that drops off USB (its probe didn't come back after a flash, its cable came loose)
would otherwise stay ``ready`` until a job tried to use it. The agent asks every few seconds
for its idle stations and reports those missing; the coordinator makes them ``suspect``, and
their canary returns them once the board is back.

What's checked, per device: the local serial ports its flash and console name, and its probe's
USB serial number (the device's ``serial``, or the flash driver's ``serial`` setting). Serial
numbers are checked on Linux only, where sysfs lists every USB device; elsewhere a probe
without a serial port can't be told from one that's gone.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from hillab.station import ports

SYSFS = "/sys/bus/usb/devices"
# A board missing for this long is reported: a probe re-enumerating after a reset (a few
# seconds) isn't.
GRACE_S = 15.0


def _norm(serial: str) -> str:
    # nrfutil prints a J-Link's serial without the leading zeros USB reports
    return serial.strip().lower().lstrip("0")


def usb_serials(root: str | Path = SYSFS) -> set[str] | None:
    """Every USB device's serial number (normalised), or None where that can't be listed."""
    if not sys.platform.startswith("linux"):
        return None
    base = Path(root)
    if not base.is_dir():
        return None
    out = set()
    for f in base.glob("*/serial"):
        try:
            out.add(_norm(f.read_text(encoding="utf-8")))
        except OSError:
            continue
    return out


def _signals(station: Any) -> tuple[list[str], list[str]]:
    """The station's local port specs and probe serial numbers."""
    specs: list[str] = []
    serials: list[str] = []
    for d in station.devices:
        if d.serial:
            serials.append(str(d.serial))
        for cfg in (d.flash, d.console):
            if cfg is None:
                continue
            port = cfg.settings.get("port")
            if isinstance(port, str) and ports.is_local(port) and port not in specs:
                specs.append(port)
            s = cfg.settings.get("serial")
            if isinstance(s, (str, int)) and str(s) not in serials:
                serials.append(str(s))
    return specs, serials


def missing(station: Any, serials: set[str] | None = None) -> list[str]:
    """What of the station's board isn't there now (empty: all of it is, or nothing can be
    checked). ``serials``: from usb_serials(), to list the bus once for several stations."""
    specs, probes = _signals(station)
    gone = [s for s in specs if not ports.present(s)]
    if serials is not None:
        gone += [f"probe {p}" for p in probes if _norm(p) not in serials]
    return gone


class Absence:
    """Which idle stations' boards have been missing for GRACE_S, with what's missing."""

    def __init__(self, grace_s: float = GRACE_S):
        self.grace_s = grace_s
        self._since: dict[str, float] = {}

    def check(self, stations: Iterable[Any], busy: set[str]) -> dict[str, str]:
        now = time.monotonic()
        serials = usb_serials()
        out: dict[str, str] = {}
        seen = set()
        for st in stations:
            sid = st.qualified_id
            seen.add(sid)
            if sid in busy:  # a job resets and reflashes it: its probe comes and goes
                self._since.pop(sid, None)
                continue
            try:
                gone = missing(st, serials)
            except Exception:  # a check that can't run says nothing
                gone = []
            if not gone:
                self._since.pop(sid, None)
                continue
            first = self._since.setdefault(sid, now)
            if now - first >= self.grace_s:
                out[sid] = ", ".join(gone)
        for sid in set(self._since) - seen:
            del self._since[sid]
        return out
