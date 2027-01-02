"""Is a station's board on this host's USB bus? A cheap check, nothing opened.

A board that drops off USB (its probe didn't come back after a flash, its cable came loose)
would otherwise stay ``ready`` until a job tried to use it. The agent asks every few seconds
for its idle stations and reports those missing; the coordinator makes them ``suspect``, and
their canary returns them once the board is back.

What's checked, per device: the local serial ports its flash and console name, and its probe's
USB serial number (the device's ``serial``, or the flash driver's ``serial`` setting). Serial
numbers are checked on Linux only, where sysfs lists every USB device; elsewhere a probe
without a serial port can't be told from one that's gone.

Only a board that should be on USB is checked: one with no power driver, or whose power driver
says its power is on (``powered``: a uhubctl port reads its state from sysfs). After a job the
station's teardown switches its power off, and its probe leaves the bus as it should. A board
whose power state can't be read isn't checked.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from hillab.station import ports

SYSFS = "/sys/bus/usb/devices"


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
        for cfg in (d.flash, *d.named_consoles().values()):
            if cfg is None:
                continue
            port = cfg.settings.get("port")
            if isinstance(port, str) and ports.is_local(port) and port not in specs:
                specs.append(port)
            s = cfg.settings.get("serial")
            if isinstance(s, (str, int)) and str(s) not in serials:
                serials.append(str(s))
    return specs, serials


def powered(station: Any) -> bool:
    """Should the station's board be on USB now: every power driver it has says it's on."""
    from hillab.station.drivers import registry

    for d in station.devices:
        cfg = d.power
        if cfg is None or cfg.driver == "none":
            continue
        cls = registry.lookup("power", cfg.driver)
        hook = getattr(cls, "powered", None)
        if hook is None:
            return False  # can't tell: don't judge
        try:
            if hook(dict(cfg.settings)) is not True:
                return False
        except Exception:
            return False
    return True


def missing(station: Any, serials: set[str] | None = None) -> list[str]:
    """What of the station's board isn't there now (empty: all of it is, nothing can be
    checked, or it's switched off). ``serials``: from usb_serials(), to list the bus once for
    several stations."""
    if not powered(station):
        return []
    specs, probes = _signals(station)
    gone = [s for s in specs if not ports.present(s)]
    if serials is not None:
        gone += [f"probe {p}" for p in probes if _norm(p) not in serials]
    return gone


def check(stations: Iterable[Any], busy: set[str]) -> dict[str, str]:
    """The idle stations whose board is missing now, with what's missing. A busy one is
    skipped: a job resets and reflashes it, and its probe comes and goes."""
    serials = usb_serials()
    out: dict[str, str] = {}
    for st in stations:
        if st.qualified_id in busy:
            continue
        try:
            gone = missing(st, serials)
        except Exception:  # a check that can't run says nothing
            continue
        if gone:
            out[st.qualified_id] = ", ".join(gone)
    return out


class Grace:
    """Of the boards reported missing, those missing for ``grace_s`` without a break: a probe
    re-enumerating after a reset (a few seconds) isn't reported."""

    def __init__(self, grace_s: float):
        self.grace_s = grace_s
        self._since: dict[str, float] = {}

    def __call__(self, scope: Iterable[str], now_missing: dict[str, str]) -> dict[str, str]:
        """``scope``: the stations this report covers (one agent's); those not missing in it
        are back."""
        now = time.monotonic()
        for sid in set(scope) - set(now_missing):
            self._since.pop(sid, None)
        return {
            sid: what
            for sid, what in now_missing.items()
            if now - self._since.setdefault(sid, now) >= self.grace_s
        }

    def missing(self, sid: str) -> bool:
        """Is the board missing as of the latest report (grace or not)."""
        return sid in self._since
