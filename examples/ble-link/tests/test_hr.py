"""Heart-rate central and peripheral: they connect, the central subscribes, and notifications
flow once a second. On BabbleSim (simulated time) or on two boards (host time)."""

import re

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


def test_notifications(subscribed, measure):
    con = subscribed("central").console
    # The rate over eight intervals: on the boards notifications can arrive in pairs (3 ms
    # apart, every 2 s), which a short window would misread.
    stamps = [_when(con, con.expect(r".*\[NOTIFICATION\] data", timeout="10s")) for _ in range(9)]
    measure("notify_period_s", (stamps[-1] - stamps[0]) / 8, min=0.95, max=1.05)
