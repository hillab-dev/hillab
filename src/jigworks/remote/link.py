"""Link quality (decision 0022, section 4): RTT, jitter and loss of an agent's tunnel.

The coordinator sends a ping frame on each agent's tunnel every ``PING_S``, carrying a sequence
number; the agent echoes it at once. From the echoes:

* **RTT**: the latest, an EWMA, and the maximum over the last minute;
* **jitter**: an EWMA (gain 1/16, as RFC 3550) of the change in RTT from one echo to the next;
* **loss**: the share of the last ``WINDOW`` pings with no echo within ``LOSS_AFTER_S``.

An attempt asks for a summary of what was seen while it ran (``since``): the record's
``environment.link``, and a ``link_jitter`` note when jitter went over the console's playout
buffer.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

PING_S = 2.0
WINDOW = 60  # pings: two minutes
LOSS_AFTER_S = 5.0
KEEP = 3600  # pings kept for attempts' summaries: two hours
RTT_ALPHA = 0.2
JITTER_GAIN = 1 / 16


@dataclass
class _Ping:
    seq: int
    sent: float  # monotonic
    rtt: float | None = None  # seconds; None: no echo (yet)
    jitter: float | None = None  # the EWMA after this echo


class LinkStats:
    """One agent's link, as the coordinator's pings measure it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pings: deque[_Ping] = deque(maxlen=KEEP)
        self._by_seq: dict[int, _Ping] = {}
        self._seq = 0
        self._last_rtt: float | None = None
        self.rtt_ewma: float | None = None
        self.jitter: float = 0.0

    def sent(self, now: float | None = None) -> int:
        """Note a ping going out; its sequence number, for the frame."""
        with self._lock:
            self._seq += 1
            p = _Ping(self._seq, time.monotonic() if now is None else now)
            if len(self._pings) == self._pings.maxlen:
                self._by_seq.pop(self._pings[0].seq, None)
            self._pings.append(p)
            self._by_seq[p.seq] = p
            return p.seq

    def echoed(self, seq: int, now: float | None = None) -> None:
        """Note a ping's echo."""
        with self._lock:
            p = self._by_seq.get(seq)
            if p is None or p.rtt is not None:
                return
            p.rtt = (time.monotonic() if now is None else now) - p.sent
            if self._last_rtt is not None:
                self.jitter += (abs(p.rtt - self._last_rtt) - self.jitter) * JITTER_GAIN
            self._last_rtt = p.rtt
            self.rtt_ewma = (
                p.rtt
                if self.rtt_ewma is None
                else self.rtt_ewma + (p.rtt - self.rtt_ewma) * RTT_ALPHA
            )
            p.jitter = self.jitter

    def to_json(self, now: float | None = None) -> dict[str, Any]:
        """The link now: ``{"measured": False}`` until the first echo."""
        now = time.monotonic() if now is None else now
        with self._lock:
            if self.rtt_ewma is None:
                return {"measured": False}
            recent = list(self._pings)[-WINDOW:]
            minute = [p.rtt for p in recent if p.rtt is not None and now - p.sent <= 60]
            return {
                "measured": True,
                "rtt_ms": _ms(self._last_rtt),
                "rtt_ewma_ms": _ms(self.rtt_ewma),
                "rtt_max_ms": _ms(max(minute)) if minute else None,
                "jitter_ms": _ms(self.jitter),
                "loss": _loss(recent, now),
            }

    def since(self, start: float, now: float | None = None) -> dict[str, Any] | None:
        """What the link did from ``start`` (monotonic) to now; None if nothing was measured."""
        now = time.monotonic() if now is None else now
        with self._lock:
            pings = [p for p in self._pings if p.sent >= start]
        rtts = [p.rtt for p in pings if p.rtt is not None]
        if not rtts:
            return None
        jitters = [p.jitter for p in pings if p.jitter is not None]
        return {
            "rtt_ms": _ms(sum(rtts) / len(rtts)),
            "rtt_max_ms": _ms(max(rtts)),
            "jitter_ms": _ms(jitters[-1]) if jitters else 0.0,
            "jitter_max_ms": _ms(max(jitters)) if jitters else 0.0,
            "loss": _loss(pings, now),
            "pings": len(pings),
        }


def _ms(s: float | None) -> float | None:
    return None if s is None else round(s * 1000, 1)


def _loss(pings: list[_Ping], now: float) -> float:
    due = [p for p in pings if now - p.sent >= LOSS_AFTER_S or p.rtt is not None]
    if not due:
        return 0.0
    lost = sum(1 for p in due if p.rtt is None or p.rtt > LOSS_AFTER_S)
    return round(lost / len(due), 3)


def jitter_note(link: dict[str, Any] | None, playout_s: float) -> str | None:
    """The ``link_jitter`` note's message, when an attempt's link jitter went over the console
    playout buffer (output timing may be off by up to that); None otherwise."""
    if not link or link.get("jitter_max_ms") is None:
        return None
    if link["jitter_max_ms"] <= playout_s * 1000:
        return None
    return (
        f"the link to the agent jittered up to {link['jitter_max_ms']:g} ms during this "
        f"attempt, over the console's {playout_s * 1000:g} ms playout buffer: console timings "
        "(response times, silence) may be off by that much"
    )
