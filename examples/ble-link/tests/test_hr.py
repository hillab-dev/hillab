"""Heart-rate central and peripheral: they connect, the central subscribes, and notifications
flow once a second. On BabbleSim (simulated time) or on two boards (host time)."""

import re
import statistics

import pytest


@pytest.fixture(scope="module")
def subscribed(started):
    started("peripheral").console.expect(r"Advertising successfully started", timeout="10s")
    started("central").console.expect(r"Connected: ", timeout="20s")
    started("peripheral").console.expect(r"HRS notifications enabled", timeout="10s")
    started("central").console.expect(r"\[SUBSCRIBED\]", timeout="10s")
    return started


def _when(con, match):
    """Simulated time from BabbleSim's line prefix; on a board, when the line arrived."""
    sim = re.search(r"@(\d+):(\d\d):(\d\d\.\d+)", match.group(0))
    if sim is None:
        return con.matched_at
    h, m, s = sim.groups()
    return int(h) * 3600 + int(m) * 60 + float(s)


def _period(stamps):
    """Seconds per notification: the median of the slopes between every two of them
    (Theil-Sen). On the boards a USB serial stall at the bench host can hold a notification back
    a second or more; the median ignores it, where the span from the first to the last doesn't."""
    return statistics.median(
        (stamps[j] - stamps[i]) / (j - i)
        for i in range(len(stamps))
        for j in range(i + 1, len(stamps))
    )


def test_notifications(subscribed, measure):
    con = subscribed("central").console

    # Notifications arrive in pairs on the boards (3 ms apart, every 2 s): take 17 there.
    # BabbleSim's simulated time has no stalls, and its run is 10 s: 9 are enough.
    def expect():
        return con.expect(r".*\[NOTIFICATION\] data", timeout="10s")

    first = expect()
    simulated = re.search(r"@\d+:\d\d:\d\d\.\d+", first.group(0)) is not None
    stamps = [_when(con, first)] + [_when(con, expect()) for _ in range(8 if simulated else 16)]
    measure("notify_period_s", _period(stamps), min=0.95, max=1.05)
