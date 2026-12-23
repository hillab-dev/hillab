"""Times that know whose clock they are on.

Bench hosts' monotonic clocks aren't synchronized, and each starts from its own zero, so the
difference of two times from two hosts is a plausible-looking number that means nothing.
A :class:`HostTime` is a float that raises :class:`ClockMismatch` instead. The difference of two
times that do share a clock is a plain float, in seconds.
"""

from __future__ import annotations

import time


class ClockMismatch(ValueError):
    """Two times from clocks that aren't synchronized were subtracted or compared."""


class HostTime(float):
    """Seconds on one host's monotonic clock.

    ``clock`` identifies the clock and ``host`` names its machine in errors. ``at`` is the time on
    that clock. The float value is the same number, except for a remote console's times: those are
    replayed on the test's own timeline (``local``), and only ``at`` is what the bench host saw
    (None when it didn't say). ``test`` marks a reading of the test's own clock, ``t.clock()``,
    which any ``local`` time may be compared with.
    """

    __slots__ = ("at", "clock", "host", "local", "test")
    at: float | None
    clock: str
    host: str
    local: bool
    test: bool

    def __new__(
        cls,
        value: float,
        clock: str,
        host: str,
        *,
        at: float | None = None,
        local: bool = False,
        test: bool = False,
    ) -> HostTime:
        self = super().__new__(cls, value)
        self.clock, self.host, self.at, self.local, self.test = clock, host, at, local, test
        return self

    def __reduce__(self) -> tuple[type[float], tuple[float]]:
        return float, (float(self),)  # outside this process it's a number like any other

    def _with(self, other: HostTime) -> tuple[float, float]:
        """Both times on one timeline, or ClockMismatch."""
        if self.clock == other.clock:
            if self.at is not None and other.at is not None:
                return self.at, other.at
            if self.local and other.local:
                return float(self), float(other)
        elif (self.test and other.local) or (other.test and self.local):
            return float(self), float(other)
        raise ClockMismatch(
            f"these times are from two clocks that aren't synchronized ({self.host} and "
            f"{other.host}), so they can't be compared. Take both from one bench host: a "
            "topology's `same_host: true` leases all its stations on one"
            if self.host != other.host
            else f"these times on {self.host} are not on one timeline, so they can't be compared"
        )

    def __sub__(self, other: float) -> float:
        if isinstance(other, HostTime):
            a, b = self._with(other)
            return a - b
        return float(self) - other

    def __add__(self, other: float) -> float:  # a time plus some seconds is still a time
        if isinstance(other, HostTime) or not isinstance(other, int | float):
            return float.__add__(self, other)
        return HostTime(
            float(self) + other,
            self.clock,
            self.host,
            at=None if self.at is None else self.at + other,
            local=self.local,
            test=self.test,
        )

    __radd__ = __add__

    def __lt__(self, other: float) -> bool:
        if isinstance(other, HostTime):
            a, b = self._with(other)
            return a < b
        return float.__lt__(self, other)

    def __le__(self, other: float) -> bool:
        if isinstance(other, HostTime):
            a, b = self._with(other)
            return a <= b
        return float.__le__(self, other)

    def __gt__(self, other: float) -> bool:
        if isinstance(other, HostTime):
            a, b = self._with(other)
            return a > b
        return float.__gt__(self, other)

    def __ge__(self, other: float) -> bool:
        if isinstance(other, HostTime):
            a, b = self._with(other)
            return a >= b
        return float.__ge__(self, other)


def here(at: float | None = None, *, test: bool = False) -> HostTime:
    """``at`` (default: now), a ``time.monotonic()`` of this host, as a HostTime."""
    from hillab.util.hostos import clock_id

    at = time.monotonic() if at is None else float(at)
    return HostTime(at, clock_id(), "the test's host", at=at, local=True, test=test)


def on_clock(t: float, clock: str, host: str) -> float:
    """``t`` as a plain number on ``clock``, to hand to a driver there. A plain float is taken
    at its word; a HostTime from another clock raises ClockMismatch."""
    if not isinstance(t, HostTime):
        return t
    if t.clock == clock and t.at is not None:
        return t.at
    raise ClockMismatch(
        f"a time from {t.host} was given to a driver on {host}, whose clock isn't synchronized "
        "with it"
    )
