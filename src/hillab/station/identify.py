"""Which of a board's ports is its console (``hillab lab identify``): open each one, reset the
board and see what each prints. It writes nothing to a port and flashes nothing.

The ports are the board's own: those of the USB device its inventory entry names, by its serial
number, its flash tool's port or its present console. When it names none that is connected, they
are the ports no other station of this host's inventory has. Another station's port is never
opened: opening an ESP32's can reset it.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from hillab.station import ports
from hillab.station.drivers.base import DriverError, described
from hillab.station.inventory import Device, DriverConfig, Station

log = logging.getLogger("hillab.identify")

LISTEN_S = 5.0  # a board's first output after a reset
LISTEN_MAX_S = 60.0
SETTLE_S = 10.0  # for the board's ports to be listed once it has power
SAMPLE_LINES, SAMPLE_CHARS = 3, 100
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[@-Z\\-_78])")


def _plain(serial: Any) -> str:
    """A USB serial number to compare: a J-Link's may be zero-padded, a probe-rs selector has the
    vendor and product first."""
    return str(serial or "").rsplit(":", 1)[-1].lstrip("0").lower()


def _serials(device: Device) -> set[str]:
    flash = device.flash.settings if device.flash else {}
    found = {
        _plain(s) for s in (device.serial, device.probe, flash.get("serial"), flash.get("probe"))
    }
    return found - {""}


def _specs(device: Device) -> list[str]:
    """The local serial ports an inventory entry names."""
    configs = [device.flash, *device.named_consoles().values()]
    named = [str(c.settings.get("port") or "") for c in configs if c is not None]
    return [p for p in named if p and ports.is_local(p)]


def _usb_boards() -> list[tuple[str | None, list[str]]]:
    """Each connected USB device with serial ports: (its serial number, its ports as an inventory
    names them, in order)."""
    from hillab.station.detect import detect, detect_listed

    sysfs = Path("/sys/class/tty").is_dir()
    found = detect(uhubctl_output="", usb_ids=[]) if sysfs else detect_listed(None, "", [])
    return [(p.serial, [p.by_id, *p.others]) for p in found.ports]


def board_ports(device: Device, others: Iterable[Device]) -> tuple[list[str], bool]:
    """(the serial ports to try, whether they are known to be this board's)."""

    def owns(d: Device, serial: str | None, names: list[str]) -> bool:
        return _plain(serial) in _serials(d) or any(
            ports.same(a, b) for a in _specs(d) for b in names
        )

    boards, others = _usb_boards(), list(others)
    own = [n for serial, names in boards if owns(device, serial, names) for n in names]
    if own or _specs(device):
        # one that isn't on USB, or that this host has no stable name for
        own += [s for s in _specs(device) if not any(ports.same(s, n) for n in own)]
        taken = [s for d in others for s in _specs(d)]
        return [p for p in own if not any(ports.same(p, t) for t in taken)], True
    free = [
        n
        for serial, names in boards
        if not any(owns(d, serial, names) for d in others)
        for n in names
    ]
    return free, False


def _candidates(device: Device, local: list[str]) -> list[DriverConfig]:
    """What each console driver could open for this board (its ``candidates()``, if it has one)."""
    from hillab.station.drivers import registry

    out = []
    for info in registry.drivers():
        ask = getattr(info.cls, "candidates", None)
        if info.slot != "console" or ask is None:
            continue
        try:
            out += [DriverConfig(driver=info.name, **s) for s in ask(device, local)]
        except Exception as e:  # a plug-in's fault doesn't hide the other drivers' ports
            log.warning("console driver %s: candidates(): %s", info.name, e)
    return out


def _sample(text: str) -> tuple[list[str], bool]:
    """(the first lines to show, whether it reads as text)."""
    text = _ANSI.sub("", text)
    good = sum((c.isprintable() and c != "\ufffd") or c in "\r\n\t" for c in text)
    lines = (
        "".join(c if c.isprintable() else " " for c in line).strip() for line in text.splitlines()
    )
    first = [line[:SAMPLE_CHARS] for line in lines if line][:SAMPLE_LINES]
    return first, bool(first) and good >= 0.9 * len(text)


def _restart(node: Any) -> str | None:
    """Reset the board, or switch it off and on. None, or why neither worked."""
    try:
        node.reset()
        return None
    except DriverError as e:
        why = str(e)
    if node.power is None or getattr(node.power, "name", "none") == "none":
        return why
    try:
        node.power.cycle()
        return None
    except DriverError as e:
        return f"{why}; {e}"


def identify(
    node: Any, device: Device, others: Iterable[Device], seconds: float = LISTEN_S
) -> dict[str, Any]:
    """Open every port ``node`` may have its console on, reset it and report what each printed.
    As JSON, since an agent sends it: ``ports`` (each with its ``driver``, ``settings``, what it
    ``printed``), ``known`` (the ports are this board's for sure) and ``not_reset``."""
    from hillab.station.drivers import make

    seconds = min(max(float(seconds), 1.0), LISTEN_MAX_S)
    others = list(others)
    if node.power is not None and getattr(node.power, "name", "none") != "none":
        node.power.on()
    deadline = time.monotonic() + SETTLE_S
    while not (found := board_ports(device, others))[0] and time.monotonic() < deadline:
        time.sleep(0.5)
    local, known = found

    tried: list[tuple[str | None, DriverConfig, Any, str | None]] = []
    extra: list[str] = []  # the consoles lent to the node, so that a reset treats them as its own
    try:
        drivers = node.consoles.drivers()
        for name, cfg in device.named_consoles().items():
            if name in drivers:
                tried.append((name, cfg, drivers[name], _open(drivers[name])))
        have = [str(cfg.settings.get("port") or "") for _, cfg, _, _ in tried]
        for cfg in _candidates(device, local):
            port = str(cfg.settings.get("port") or "")
            if port and any(h and ports.same(h, port) for h in have):
                continue
            con = make("console", cfg, device, node.actions)
            key = f"identify:{len(extra)}"
            node._others[key] = con
            extra.append(key)
            tried.append((None, cfg, con, _open(con)))
        for _, _, con, _ in tried:
            con.mark()
        before = [len(con.output) for _, _, con, _ in tried]
        not_reset = _restart(node) if tried else None
        if tried:
            time.sleep(seconds)
        out = []
        for (name, cfg, con, error), start in zip(tried, before, strict=True):
            text = con.output[start:]
            lines, readable = _sample(text)
            gone = getattr(con, "_gone", None)
            out.append(
                {
                    "name": name,
                    "driver": cfg.driver,
                    "settings": _shown(cfg.settings),
                    "about": described(con),
                    "error": error or (str(gone) if gone else None),
                    "chars": len(text),
                    "lines": lines,
                    "readable": readable,
                }
            )
    finally:
        for key in extra:
            con = node._others.pop(key)
            with contextlib.suppress(Exception):
                con.close()
    return {"ports": out, "known": known, "not_reset": not_reset}


# The settings a lease holder may see (others, a plug-in's password say, stay on the agent)
SHOWN = ("port", "baud", "dtr", "rts", "target", "channel")


def _shown(settings: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in settings.items() if k in SHOWN}
    if ports.is_network(port := str(out.get("port") or "")):
        url = urlsplit(port)  # the address without a user, password or options
        out["port"] = f"{url.scheme}://{url.netloc.rpartition('@')[2]}"
    return out


def _open(con: Any) -> str | None:
    try:
        if not con.is_open:
            con.open()
        return None
    except DriverError as e:
        return str(e)


def other_devices(station: Station, role: str, stations: Iterable[Station]) -> list[Device]:
    """Every other device of this host's inventory, this station's own included."""
    return [d for d in station.devices if d.role != role] + [
        d for st in stations if st.qualified_id != station.qualified_id for d in st.devices
    ]


def suggestion(result: dict[str, Any], expect: str | None = None) -> str | None:
    """The inventory's console entry for what printed text, or None if nothing did. With several,
    the default is the one that printed what the canary expects, else the one that printed most."""
    heard = [p for p in result["ports"] if p["readable"]]
    if not heard:
        return None
    if len(heard) == 1:
        return f"console: {_entry(heard[0])}"

    def rank(p: dict[str, Any]) -> tuple[bool, int]:
        try:
            hit = bool(expect and re.search(expect, "\n".join(p["lines"])))
        except re.error:
            hit = False
        return hit, p["chars"]

    default = max(heard, key=rank)
    rows = ["consoles:"]
    for i, p in enumerate(heard):
        named = p["name"] if p["name"] not in (None, "console") else f"port{i}"
        rows.append(f"  {named}: {_entry(p, default=p is default)}")
    return "\n".join(rows)


def _entry(p: dict[str, Any], default: bool = False) -> str:
    def value(v: Any) -> str:
        plain = isinstance(v, str) and re.fullmatch(r"/[\w./+-]+", v)
        return v if plain else json.dumps(v)

    fields = [f"driver: {p['driver']}", *(f"{k}: {value(v)}" for k, v in p["settings"].items())]
    return "{ " + ", ".join([*fields, *(["default: true"] if default else [])]) + " }"
