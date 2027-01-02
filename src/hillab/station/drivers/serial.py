"""``serial`` console driver (pyserial)."""

from __future__ import annotations

import contextlib
import errno
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from hillab.placement import Requirement
from hillab.station.drivers.base import ActionLog, Console, DeviceGone, DriverError

# macOS keeps a USB-serial device listed, node and all, while its hub port is switched off, and
# until the board re-enumerates after power returns; opening that stale node fails with EBUSY,
# EINVAL or ENXIO ("Device not configured"), or finds no node at all between the old one going
# and the new one appearing, whichever moment it's caught at. Seen on the
# reference bench's Intel Mac (CP2102N on a VL817 hub): the console was opened ~0.3 s after
# power-on and the attempt was `broken`. Retry such an open this long.
STALE_OPEN_S = 10.0
STALE_ERRNOS = (errno.EBUSY, errno.EINVAL, errno.ENXIO, errno.ENODEV)


class SerialConsole(Console):
    name = "serial"
    slot = "console"
    maturity = "proven"

    def __init__(
        self,
        port: str,
        baud: int = 115200,
        log_path: Path | None = None,
        actions: ActionLog | None = None,
        dtr: bool | None = None,
        rts: bool | None = None,
    ):
        super().__init__(log_path, actions)
        self.port = port
        self.baud = int(baud)
        self.dtr, self.rts = dtr, rts
        self._serial: Any = None
        self._thread: threading.Thread | None = None
        self._gen = 0
        self.device: str | None = None  # what self.port resolved to when last opened

    @classmethod
    def candidates(cls, device: Any, local: list[str]) -> list[dict[str, Any]]:
        """One per serial port the board may have (``hillab lab identify``)."""
        from hillab.station import ports

        flash = device.flash
        # the flash tool's port on an ESP32: its DTR and RTS are wired to reset and boot mode
        wired = flash.settings.get("port") if flash and flash.driver == "esptool" else None
        quiet = {"dtr": False, "rts": False}
        return [{"port": p, **(quiet if wired and ports.same(p, wired) else {})} for p in local]

    def describe(self) -> str:
        from hillab.station import ports

        port = self.port
        if ports.is_network(port):
            from urllib.parse import urlsplit

            # the address without a user, password or options
            url = urlsplit(port)
            port = f"{url.scheme}://{url.netloc.rpartition('@')[2]}"
        elif self.device not in (None, port):
            port = f"{port} ({self.device})"
        return f"{self.name} {port} at {self.baud} baud"

    def _open(self) -> None:
        self._connect()

    def _connect(self) -> None:
        import serial  # pyserial

        deadline = time.monotonic() + STALE_OPEN_S
        while True:
            try:
                self._connect_once()
                return
            except DriverError as e:
                cause = e.__cause__
                stale = sys.platform == "darwin" and (
                    isinstance(e, DeviceGone)  # the old node gone, the new one not there yet
                    or (
                        isinstance(cause, serial.SerialException)
                        and getattr(cause, "errno", None) in STALE_ERRNOS
                    )
                )
                if not stale or time.monotonic() > deadline:
                    raise
            time.sleep(0.5)

    def _connect_once(self) -> None:
        import serial  # pyserial

        from hillab.station import ports

        device = ports.resolve(self.port)
        if device is None:
            raise DeviceGone(f"serial port {self.port} does not exist")
        self.device = device
        try:
            ser = serial.serial_for_url(device, baudrate=self.baud, timeout=0.1, do_not_open=True)
            # Boards like ESP32 DevKitC wire DTR/RTS to reset and boot-mode pins: set them before
            # opening so opening the console doesn't glitch the chip into reset.
            if self.dtr is not None:
                ser.dtr = bool(self.dtr)
            if self.rts is not None:
                ser.rts = bool(self.rts)
            ser.open()
            self._serial = ser
        except serial.SerialException as e:
            if not ports.present(self.port):
                raise DeviceGone(f"serial port {self.port} disappeared: {e}") from e
            raise DriverError(f"cannot open {self.port}: {e}", code="console_open_failed") from e
        self._gen += 1
        self._thread = threading.Thread(
            target=self._reader, args=(self._gen,), name=f"serial:{self.port}", daemon=True
        )
        self._thread.start()

    def _reader(self, gen: int) -> None:
        import serial

        ser = self._serial
        while not self._closed and gen == self._gen:
            try:
                # read(4096) would wait out the whole timeout before returning, so a line could
                # arrive up to 100 ms before we stamp it: take the first byte as soon as it's
                # there, then whatever else is waiting.
                data = ser.read(1)
                if data and ser.in_waiting:
                    data += ser.read(ser.in_waiting)
            except (serial.SerialException, OSError, TypeError, AttributeError) as e:
                if self._closed or gen != self._gen:
                    return
                self._set_gone(DeviceGone(f"serial port {self.port} lost: {e}"))
                return
            if data:
                self._feed(data)

    # Sharing the port with a flash tool (ESP32: esptool and the console use one UART) ------------
    def pause(self) -> None:
        """Release the port (keeping the buffer and log) so another program can use it."""
        with self.actions.track(self.name, "pause", self.port):
            self._gen += 1
            if self._serial is not None:
                with contextlib.suppress(Exception):
                    self._serial.close()
            if self._thread is not None:
                self._thread.join(timeout=2)
            self._serial = None

    def resume(self) -> None:
        with self.actions.track(self.name, "resume", self.port):
            self._connect()
            with self._cond:
                self._gone = None  # a port that went away during a handover or power cycle is back

    def pulse_reset(self) -> None:
        """Reset the chip through the DTR/RTS auto-reset circuit, like ``esptool --after hard_reset``."""
        import time

        with self.actions.track(self.name, "reset", "RTS pulse"):
            if self._serial is None:
                raise DriverError("console is not open", code="reset_failed")
            self._serial.dtr = False
            self._serial.rts = True
            time.sleep(0.1)
            self._serial.rts = False

    def _write(self, data: bytes) -> None:
        import serial

        try:
            # No flush(): tcdrain() blocks until the far end reads, which can deadlock on PTYs.
            self._serial.write(data)
        except (serial.SerialException, OSError) as e:
            err = DeviceGone(f"serial port {self.port} lost: {e}")
            self._set_gone(err)
            raise err from e

    def _close(self) -> None:
        if self._serial is not None:
            with contextlib.suppress(Exception):
                self._serial.close()
        if self._thread is not None:
            self._thread.join(timeout=1)

    @staticmethod
    def requires(settings: dict | None = None) -> list[Requirement]:
        return [Requirement("access", "serial", "the serial console")]

    def requirements(self) -> list[Requirement]:
        return self.requires()

    def self_check(self) -> list[tuple[bool, str]]:
        import sys

        from hillab.station import ports

        if ports.is_network(self.port):
            return [(True, f"console {self.port} (network)")]
        try:
            device = ports.resolve(self.port)
        except DriverError as e:
            return [(False, str(e))]
        if device is None:
            return [(False, f"console port {self.port} does not exist")]
        shown = self.port if device == self.port else f"{self.port} ({device})"
        if not os.access(device, os.R_OK | os.W_OK):
            fix = (
                "add yourself to the dialout group"
                if sys.platform.startswith("linux")
                else "check the device's permissions"
            )
            return [(False, f"no read/write access to {shown} ({fix})")]
        return [(True, f"console port {shown}")]
