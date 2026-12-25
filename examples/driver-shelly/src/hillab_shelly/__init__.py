"""HIL Lab drivers for a Shelly Gen2+ smart plug (Plus Plug US, Plug US Gen4, ...).

A separately installed package, as any lab's own drivers would be (decision 0021). It talks to
the plug's local RPC API over HTTP, with no cloud account: ``Switch.Set`` and
``Switch.GetStatus`` on its ``switch:0``, which has a power meter.

Inventory::

    devices:
      - role: dut
        target: nrf52840dk/nrf52840
        power: { driver: shelly, host: 192.168.4.50, off_time: 5 }
    instruments:
      - { id: plug, kind: meter, driver: shelly, host: 192.168.4.50 }

``password`` (both): the plug's, when it has one (digest auth, user ``admin``); ``env:NAME``
reads it from the environment of the process that opens the driver (the agent's).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from array import array
from typing import Any

from hillab.station.drivers.base import ActionLog, DriverError
from hillab.station.drivers.meter import Series, parse_rate
from hillab.util.timefmt import parse_duration

__all__ = ["ShellyMeter", "ShellyPower", "ShellyRpc"]

# The plug's own errors, as HIL Lab diagnoses them: one it can't reach is the bench's fault
# (retry on a sibling); a refused password is the inventory's.
DIAGNOSES = {
    "plug_unreachable": ("power_failed", "station"),
    "plug_auth_failed": ("plug_auth_failed", "test"),
    "plug_error": ("power_failed", "station"),
}


class ShellyRpc:
    """Calls to one plug's ``/rpc`` endpoint, with SHA-256 digest auth when it has a
    password (Shelly's RFC 7616 scheme; ``urllib``'s handler can't do SHA-256 everywhere)."""

    def __init__(self, host: str, password: str | None = None, timeout: float = 5.0):
        self.host = host
        self.password = _resolve(password)
        self.timeout = float(timeout)
        self._lock = threading.Lock()  # one request at a time: the plug is small

    def call(self, method: str, **params: Any) -> Any:
        # compact JSON, spaces as %20: the plug keeps a `+` literally (an SSID with a space)
        query = urllib.parse.urlencode(
            {
                k: v if isinstance(v, str) else json.dumps(v, separators=(",", ":"))
                for k, v in params.items()
            },
            quote_via=urllib.parse.quote,
        )
        uri = f"/rpc/{method}" + (f"?{query}" if query else "")
        with self._lock:
            try:
                return self._get(uri, None)
            except urllib.error.HTTPError as e:
                if e.code != 401:
                    raise self._error(method, e) from None
                if not self.password:
                    raise DriverError(
                        f"shelly {self.host}: the plug wants a password; set `password`",
                        code="plug_auth_failed",
                    ) from None
                challenge = e.headers.get("WWW-Authenticate", "")
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                raise _unreachable(self.host, e) from None
            try:
                return self._get(uri, self._authorization(challenge, uri))
            except urllib.error.HTTPError as e:
                if e.code == 401:
                    raise DriverError(
                        f"shelly {self.host}: the plug refused the password",
                        code="plug_auth_failed",
                    ) from None
                raise self._error(method, e) from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                raise _unreachable(self.host, e) from None

    def _get(self, uri: str, authorization: str | None) -> Any:
        req = urllib.request.Request(f"http://{self.host}{uri}")
        if authorization:
            req.add_header("Authorization", authorization)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read() or b"null")

    def _authorization(self, challenge: str, uri: str) -> str:
        fields = dict(re.findall(r'(\w+)="?([^",]*)"?', challenge))
        realm, nonce = fields.get("realm", ""), fields.get("nonce", "")

        def h(text: str) -> str:
            return hashlib.sha256(text.encode()).hexdigest()

        cnonce, nc = secrets.token_hex(8), "00000001"
        ha1 = h(f"admin:{realm}:{self.password}")
        ha2 = h(f"GET:{uri}")
        response = h(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
        return (
            f'Digest username="admin", realm="{realm}", nonce="{nonce}", uri="{uri}", '
            f'algorithm=SHA-256, response="{response}", qop=auth, nc={nc}, cnonce="{cnonce}"'
        )

    def _error(self, method: str, e: urllib.error.HTTPError) -> DriverError:
        try:
            body = json.loads(e.read() or b"{}")
            msg = body.get("message") or body
        except ValueError:
            msg = e.reason
        return DriverError(f"shelly {self.host}: {method}: {msg}", code="plug_error")


# how long a switch may take to report its new output after Switch.Set (seconds)
SETTLE = 2.0


def _equipment(settings: dict[str, Any] | None = None) -> list[Any]:
    """The plug, as shared equipment (the drivers' ``equipment`` hook): every station on it
    goes when it does. Nothing on a HIL Lab older than the hook."""
    try:
        from hillab.station.drivers.base import EquipmentRef
    except ImportError:  # pragma: no cover
        return []
    host = str((settings or {}).get("host") or "")
    return [EquipmentRef("plug", host)] if host else []


def _unreachable(host: str, e: BaseException) -> DriverError:
    """A plug that doesn't answer is at fault itself, not the board behind it."""
    text = f"shelly {host}: unreachable ({_reason(e)})"
    try:
        return DriverError(text, code="plug_unreachable", equipment=f"plug:{host}")
    except TypeError:  # a HIL Lab from before shared equipment
        return DriverError(text, code="plug_unreachable")


def _equipment_check(piece_id: str, settings: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Does the plug answer? Switches nothing. HIL Lab asks before it returns a plug to use."""
    s = settings or {}
    rpc, switch = ShellyRpc(str(s.get("host") or ""), s.get("password")), int(s.get("switch") or 0)
    try:
        on = rpc.call("Switch.GetStatus", id=switch).get("output")
    except DriverError as e:
        return False, str(e)
    return True, f"shelly {rpc.host} answers: switch:{switch} {'on' if on else 'off'}"


# a plug's start, worked out from its uptime, moves a little from one answer to the next
BOOT_SLACK = 10.0
_boots: dict[str, tuple[float, str]] = {}  # host -> (when it started, what stands for that)


def _equipment_seen(piece_id: str, settings: dict[str, Any] | None = None) -> str | None:
    """When the plug last started, which changes with a power cycle; None when it doesn't
    answer; "" when that can't be told (it refuses the password). HIL Lab returns a
    quarantined plug to use when it's seen again."""
    try:
        from hillab.station.equipment import Watch  # noqa: F401
    except ImportError:  # a HIL Lab that would wait for the plug in its agent's heartbeat
        return ""
    s = settings or {}
    rpc = ShellyRpc(str(s.get("host") or ""), s.get("password"))
    try:
        uptime = rpc.call("Sys.GetStatus").get("uptime")
    except DriverError as e:
        return None if e.code == "plug_unreachable" else ""
    if not isinstance(uptime, int | float):
        return "up"
    started = time.time() - uptime
    last = _boots.get(rpc.host)
    token = last[1] if last and abs(started - last[0]) <= BOOT_SLACK else f"{started:.0f}"
    _boots[rpc.host] = (started, token)
    return token


class ShellyPower:
    """The plug's relay as a device's power. ``cycle`` turns it off for ``off_time`` seconds
    and checks that it came back on."""

    slot = "power"
    name = "shelly"
    maturity = "proven"  # on a Shelly Plug US Gen4, locally and through an agent
    diagnoses = DIAGNOSES
    equipment = staticmethod(_equipment)
    equipment_check = staticmethod(_equipment_check)
    equipment_seen = staticmethod(_equipment_seen)

    def __init__(
        self,
        host: str,
        password: str | None = None,
        switch: int = 0,
        off_time: float = 5.0,
        timeout: float = 5.0,
        # False when the console's USB-serial bridge has its own power (the board is on the
        # plug, its debug port on the bench host's USB): the port stays while the board is
        # off, so the console keeps reading through a power cycle, as uhubctl's setting
        powers_console: bool = True,
        actions: ActionLog | None = None,
    ):
        self.rpc = ShellyRpc(host, password, timeout)
        self.switch = int(switch)
        self.off_time = float(off_time)
        self.powers_console = bool(powers_console)
        self.actions = actions or ActionLog()

    def _set(self, on: bool) -> None:
        self.rpc.call("Switch.Set", id=self.switch, on=on)
        # the plug can report its old output for a moment after Switch.Set: poll briefly
        deadline = time.monotonic() + SETTLE
        while True:
            status = self.rpc.call("Switch.GetStatus", id=self.switch)
            if bool(status.get("output")) == on or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        if bool(status.get("output")) != on:
            raise DriverError(
                f"shelly {self.rpc.host}: switch:{self.switch} is still "
                f"{'on' if status.get('output') else 'off'}",
                code="plug_error",
            )

    def on(self) -> None:
        with self.actions.track(self.name, "on", self.rpc.host):
            self._set(True)

    def off(self) -> None:
        with self.actions.track(self.name, "off", self.rpc.host):
            self._set(False)

    def cycle(self) -> None:
        with self.actions.track(self.name, "cycle", f"{self.rpc.host} off {self.off_time:g}s"):
            self._set(False)
            time.sleep(self.off_time)
            self._set(True)

    def self_check(self) -> list[tuple[bool, str]]:
        try:
            info = self.rpc.call("Shelly.GetDeviceInfo")
            status = self.rpc.call("Switch.GetStatus", id=self.switch)
        except DriverError as e:
            return [(False, str(e))]
        state = "on" if status.get("output") else "off"
        return [
            (
                True,
                f"shelly {info.get('model', '?')} gen{info.get('gen', '?')} "
                f"fw {info.get('ver', '?')} at {self.rpc.host}: switch:{self.switch} {state}",
            )
        ]


class ShellyMeter:
    """The plug's meter: the current its socket delivers, in amperes, at mains voltage. A
    board's USB supply draws little there, and the plug updates about twice a second, so it
    shows whether a board is drawing at all and what a power cycle does, not sleep currents."""

    slot = "meter"
    name = "shelly"
    maturity = "proven"  # on a Shelly Plug US Gen4, locally and through an agent
    diagnoses = DIAGNOSES
    equipment = staticmethod(_equipment)
    equipment_check = staticmethod(_equipment_check)
    equipment_seen = staticmethod(_equipment_seen)
    max_rate_hz = 2.0

    def __init__(
        self,
        host: str,
        password: str | None = None,
        switch: int = 0,
        timeout: float = 5.0,
        actions: ActionLog | None = None,
    ):
        self.rpc = ShellyRpc(host, password, timeout)
        self.switch = int(switch)
        self.actions = actions or ActionLog()

    def _current(self) -> float:
        status = self.rpc.call("Switch.GetStatus", id=self.switch)
        return float(status.get("current") or 0.0)

    def read(self, duration: str | float = "10ms") -> float:
        """The plug's latest current (A); ``duration`` is shorter than its update period."""
        parse_duration(duration)
        with self.actions.track(self.name, "read", self.rpc.host):
            return self._current()

    def sample(self, rate: str | float = "2Hz", duration: str | float = "5s") -> Series:
        hz, seconds = parse_rate(rate), parse_duration(duration)
        if hz > self.max_rate_hz:
            raise DriverError(
                f"shelly meter samples at most {self.max_rate_hz:g} Hz (asked {hz:g})",
                code="bad_config",
            )
        n = max(1, round(hz * seconds))
        values = array("d")
        start = time.monotonic()
        with self.actions.track(self.name, "sample", f"{hz:g}Hz {seconds:g}s"):
            for i in range(n):
                time.sleep(max(0.0, start + i / hz - time.monotonic()))
                values.append(self._current())
        return Series(hz, values, start)

    def close(self) -> None:
        pass

    def self_check(self) -> list[tuple[bool, str]]:
        try:
            return [(True, f"shelly meter at {self.rpc.host}: {self._current():.3f} A now")]
        except DriverError as e:
            return [(False, str(e))]


def _resolve(password: str | None) -> str | None:
    if password and password.startswith("env:"):
        return os.environ.get(password[4:]) or None
    return password or None


def _reason(e: BaseException) -> str:
    return str(getattr(e, "reason", e) or type(e).__name__)
