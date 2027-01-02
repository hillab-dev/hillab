"""``rtt`` console driver: SEGGER RTT through a debug probe, with pyOCD (decision 0028, D67).

For boards whose console is RTT rather than a UART. pyOCD attaches without halting the chip,
finds the RTT control block by scanning RAM, and polls an up channel; ``send`` writes a down
channel. J-Link probes go through pyOCD's J-Link support (``pylink-square``, which pyOCD
installs, and SEGGER's J-Link library); CMSIS-DAP and ST-Link probes need nothing more.

The control block exists only once the firmware has set it up, and moves or resets with every
flash, reset and power cycle: the reader reattaches whenever reading fails, and keeps trying
while the probe or the chip is away. Output written before it finds the block stays in the
channel's buffer and is read then. Flashing through the same probe pauses the console first
(the probe is opened by one program at a time), as a shared serial port is. Consoles on several
channels of one probe share a session (``station/probes.py``).
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hillab.placement import Requirement
from hillab.station import probes
from hillab.station.drivers.base import ActionLog, Console, DeviceGone, DriverError, ExpectTimeout

BLOCK_ID = b"SEGGER RTT"  # what the control block starts with
CHUNK = 1024  # bytes of RAM per read while looking for it
POLL_S = 0.02  # between reads of the up channel while it has nothing
SEND_TIMEOUT_S = 5.0  # for the board to take what's sent (its down buffer is small)
TURN_S = 0.25  # between looks at whether to go on waiting for another console on the probe
RETRY_S = 0.5  # between attempts to attach while the probe, chip or control block isn't there
# How long a probe not yet seen since the console started may be missing before it counts as
# gone (device_gone): a J-Link takes a few seconds to enumerate after its board is powered on.
# A probe that was attached and then disappears is gone at once: the console lets go of the
# probe for power cycles and flashing, so nothing else takes it off the bus.
GONE_AFTER_S = 10.0
# How long the probe may be there without a control block before whoever watches the console is
# told: firmware that has one sets it up well within this, a reset or a flash included.
NO_BLOCK_NOTE_S = 5.0


def pyocd_serial(serial: str) -> str:
    """pyOCD names a J-Link by its serial without the leading zeros probe-rs and udev show."""
    return serial.lstrip("0") or serial


class _Stopped(Exception):
    """The console wants its probe back, in the middle of a search."""


def _find_id(target: Any, start: int, length: int, check: Callable[[], None]) -> int | None:
    """The address of the control block's ID in a RAM region."""
    tail = b""
    for at in range(start, start + length, CHUNK):
        check()
        data = tail + bytes(target.read_memory_block8(at, min(CHUNK, start + length - at)))
        if (i := data.find(BLOCK_ID)) >= 0:
            return at - len(tail) + i
        tail = data[-(len(BLOCK_ID) - 1) :]
    return None


def find_control_block(
    target: Any, block_type: Any, check: Callable[[], None] = lambda: None
) -> Any:
    """The RTT control block, started: in the chip's default RAM region, else in each other RAM
    region of its memory map. pyOCD's own search covers only the default one, which isn't always
    where the firmware's RAM is: the MCXA153's is SRAMX at 0x04000000, and Zephyr puts the block
    in SRAM at 0x20000000. It also can't be stopped, and where there's no block it reads all of
    the RAM: half a minute for an nRF52840's 256 KB through its J-Link. ``check`` is called
    between reads, and ends the search by raising. Raises the first region's error if no region
    has the block (the firmware hasn't set it up yet, or has no RTT)."""
    regions = [r for r in target.memory_map if getattr(r, "is_ram", False)]
    regions.sort(key=lambda r: not getattr(r, "is_default", False))  # the rest keep their order
    first: Exception | None = None
    for region in regions:
        try:
            address = _find_id(target, region.start, region.length, check)
            if address is not None:
                cb = block_type.from_target(target, address=address)
                cb.start()
                return cb
        except (_Stopped, probes.Yield):
            raise
        except Exception as e:
            first = first or e
    raise first or RuntimeError("Control block not found")


class _Link:
    """One pyOCD session on the probe, with the RTT control block found in it."""

    def __init__(
        self, uid: str | None, target: str, frequency: int | None, check: Callable[[], None]
    ):
        from pyocd.core.helpers import ConnectHelper  # pyright: ignore[reportMissingImports]
        from pyocd.debug.rtt import GenericRTTControlBlock  # pyright: ignore[reportMissingImports]

        options: dict[str, Any] = {}
        if frequency:
            options["frequency"] = int(frequency)
        session = ConnectHelper.session_with_chosen_probe(
            unique_id=uid,
            target_override=target,
            connect_mode="attach",  # don't halt or reset the running firmware
            blocking=False,
            options=options,
        )
        if session is None:
            raise DriverError(f"no probe {uid or ''} for RTT", code="device_gone")
        session.open()
        self.session = session
        try:
            if session.board is None:
                raise DriverError("pyocd opened no board for RTT", code="device_gone")
            cb = find_control_block(session.board.target, GenericRTTControlBlock, check)
        except Exception:
            self.close()
            raise
        self.up = cb.up_channels
        self.down = cb.down_channels

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.session.close()


class RttConsole(Console):
    name = "rtt"
    slot = "console"
    maturity = "proven"  # the reference bench's nRF52840 DK, nRF5340 DK and FRDM-MCXA153

    def __init__(
        self,
        target: str,
        serial: str | None = None,
        probe: str | None = None,
        channel: int = 0,
        frequency: int | None = None,
        log_path: Path | None = None,
        actions: ActionLog | None = None,
    ):
        super().__init__(log_path, actions)
        self.target = target
        self.serial = serial
        self.probe = probe  # pyOCD's unique id, when it isn't the device's serial
        self.channel = int(channel)
        self.frequency = frequency
        self._link: Any = None
        # the probe, shared with the other RTT consoles on it: everyone takes turns
        self.probe_owner = probes.owner(self._uid())
        self._thread: threading.Thread | None = None
        self._gen = 0
        self.attached = threading.Event()  # set while the control block is found
        self.found = False  # the control block was found since the reader last started
        self.paused = False  # let go of the probe while the board's power is off (handle.py)

        self._no_block_since: float | None = None  # the probe's there, with no block since then

    def describe(self) -> str:
        probe = f"probe {self._uid()}" if self.probe_serial else "the only probe attached"
        return f"{self.name} through {probe}, target {self.target}, channel {self.channel}"

    @property
    def probe_serial(self) -> str | None:
        """The probe this console reads through: a flash driver on it borrows it (handle.py)."""
        return self.probe or self.serial

    def _uid(self) -> str | None:
        return pyocd_serial(self.probe_serial) if self.probe_serial else None

    # ------------------------------------------------------------------ the probe

    def _connect(self, gen: int) -> Any:
        """A link to the chip with its control block found, for the reader ``gen`` (tests replace
        this)."""

        def check() -> None:  # called only while the probe answers
            if self._closed or gen != self._gen:
                raise _Stopped
            self._look_for_block()
            self.probe_owner.check()

        return _Link(self._uid(), self.target, self.frequency, check)

    def _look_for_block(self) -> None:
        """Still no control block, with the probe there: says so once it has been a while."""
        now = time.monotonic()
        if self._no_block_since is None:
            self._no_block_since = now
        elif self._standing is None and now - self._no_block_since >= NO_BLOCK_NOTE_S:
            self._note(
                "rtt: no RTT control block found yet. Is the board running, and its firmware "
                "built with an RTT console? Still looking",
                standing=True,
            )

    def _drop(self) -> None:
        """The session stopped working, for the other consoles on the probe too."""
        link, self._link = self._link, None
        self.attached.clear()
        self.probe_owner.failed(link)

    def _attach(self, gen: int) -> Any:
        """The probe's session: another console's, or a new one. While another console looks for
        the control block, so does this one, as far as who watches it is concerned."""
        while not self.probe_owner.turn.acquire(timeout=TURN_S):
            if self._closed or gen != self._gen:
                raise _Stopped
            self._look_for_block()
        try:
            if self._closed or gen != self._gen:
                raise _Stopped
            self.probe_owner.check()
            return self.probe_owner.link(self, lambda: self._connect(gen))
        finally:
            self.probe_owner.turn.release()

    def _reader(self, gen: int) -> None:
        missing_since: float | None = None  # since when pyOCD hasn't found the probe
        seen = False  # attached to the probe since this reader started
        while not self._closed and gen == self._gen:
            if self._link is None:
                try:
                    self._link = self._attach(gen)
                    self.attached.set()
                    self.found = True
                    missing_since = None
                    self._no_block_since = None
                    seen = True
                    if self._standing is not None:
                        self._note("rtt: found the RTT control block", standing=False)
                except _Stopped:
                    return
                except probes.Yield:
                    time.sleep(POLL_S)  # whoever wants the probe gets it first
                    continue
                except Exception as e:
                    if isinstance(e, DriverError) and e.code == "device_gone":  # no probe
                        now = time.monotonic()
                        self._no_block_since = None
                        if missing_since is None:
                            missing_since = now
                        if seen or now - missing_since >= GONE_AFTER_S:
                            # pulled, or its USB died: an expect or send now says so
                            why = "was attached" if seen else f"not seen for {GONE_AFTER_S:g}s"
                            self._set_gone(
                                DeviceGone(f"rtt: probe {self._uid() or ''} gone ({why})")
                            )
                            return
                    else:
                        missing_since = None
                        self._look_for_block()
                    time.sleep(RETRY_S)  # the chip is resetting, off, or not yet running RTT
                    continue
            try:
                with self.probe_owner.turn:
                    if gen != self._gen or self._link is None:
                        return
                    data = bytes(self._link.up[self.channel].read())
            except Exception:
                # a reset or power cycle moved the block, or the probe went: find it again
                self._drop()
                continue
            if data:
                self._feed(data)
            else:
                time.sleep(POLL_S)

    def _start(self) -> None:
        self._gen += 1
        self._no_block_since = None
        self.found = False  # a flash or power cycle since: the new firmware's block
        self._thread = threading.Thread(
            target=self._reader, args=(self._gen,), name=f"rtt:{self.target}", daemon=True
        )
        self._thread.start()

    def _stop(self) -> None:
        self._gen += 1
        with self.probe_owner.wanted():
            if self._thread is not None:
                self._thread.join(timeout=5)
                self._thread = None
            self._link = None
            self.attached.clear()
            self.probe_owner.leave(self)

    # ------------------------------------------------------------------ console hooks

    def _open(self) -> None:
        self._start()

    def _close(self) -> None:
        self._stop()

    def _write(self, data: bytes) -> None:
        deadline = time.monotonic() + SEND_TIMEOUT_S
        while data:
            with self.probe_owner.turn:
                link = self._link
                if self.probe_owner.current(link):
                    try:
                        n = link.down[self.channel].write(data)
                    except Exception as e:
                        raise DriverError(
                            f"rtt: writing down channel {self.channel} failed: {e}",
                            code="console_open_failed",
                        ) from e
                    data = data[n:]
            if data:
                if time.monotonic() > deadline:
                    raise DriverError(
                        f"rtt: the board didn't take input on down channel {self.channel} "
                        f"within {SEND_TIMEOUT_S:g}s (no RTT control block, or its buffer "
                        "stayed full)",
                        code="console_open_failed",
                    )
                time.sleep(POLL_S)

    def expect(self, pattern: Any, timeout: str | float = 10) -> Any:
        try:
            return super().expect(pattern, timeout)
        except ExpectTimeout as e:
            if e.received_any or self.found or self._link is not None:
                raise
            # nothing, and no control block in RAM the whole time: the image has no RTT
            # console (built for a UART), not a board that stopped talking
            raise DriverError(
                f"rtt: no RTT control block in the running firmware within {e.timeout:g}s: "
                "is the image built with an RTT console (Zephyr: CONFIG_USE_SEGGER_RTT=y, "
                "CONFIG_RTT_CONSOLE=y)? This station's console is RTT.",
                code="no_rtt_block",
            ) from e

    # sharing the probe with a flash tool ----------------------------------------------------
    def pause(self) -> None:
        """Let go of the probe (keeping the buffer and log) so the flash tool can open it."""
        with self.actions.track(self.name, "pause", self.probe_serial or self.target):
            self._stop()

    def resume(self) -> None:
        with self.actions.track(self.name, "resume", self.probe_serial or self.target):
            with self._cond:
                self._gone = None
            self._start()

    # ------------------------------------------------------------------ checks

    @staticmethod
    def requires(settings: dict | None = None) -> list[Requirement]:
        return [Requirement("access", "probe", "pyocd")]

    def requirements(self) -> list[Requirement]:
        return self.requires()

    def self_check(self) -> list[tuple[bool, str]]:
        try:
            from pyocd.core.helpers import ConnectHelper  # pyright: ignore[reportMissingImports]
        except ImportError:
            from hillab.util.install import extra_hint

            return [(False, f"pyocd missing: rtt {extra_hint('pyocd')}")]
        if not self.probe_serial:
            return [(True, "rtt through the only probe attached")]
        uid = self._uid()
        # one user of the probe library at a time (a reader may be reading)
        with self.probe_owner.wanted(), self.probe_owner.turn:
            probes = ConnectHelper.get_all_connected_probes(blocking=False)
        if any(p.unique_id == uid for p in probes):
            return [(True, f"probe {uid} visible to pyocd for RTT")]
        return [(False, f"probe {uid} not visible to pyocd (RTT)")]
