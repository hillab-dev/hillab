"""GATT write-without-response throughput between a central and a peripheral, both ways at
once: each side writes as fast as it can and prints its rate once a second
(``write_cmd_cb: count= N, len= N, rate= N bps.``). The first second (MTU exchange, ramp-up)
is skipped; the median of the next five is the measurement, one per direction."""

import statistics

import pytest

RATE = r"write_cmd_cb: count= \d+, len= \d+, rate= (\d+) bps"
SAMPLES = 5


@pytest.fixture(scope="module")
def connected(started):
    started("peripheral").console.expect(r"Advertising successfully started", timeout="10s")
    started("central").console.expect(r"MTU exchange successful", timeout="20s")
    return started


def _rates(con):
    rates = []
    while len(rates) < SAMPLES + 1:
        bps = int(con.expect(RATE, timeout="5s").group(1))
        if bps or rates:  # skip the zero lines before the first write completes
            rates.append(bps)
    return rates[1:]  # and the first, partial second


def test_throughput(connected, measure):
    for role in ("central", "peripheral"):
        rates = _rates(connected(role).console)
        measure(f"{role}_kbps", statistics.median(rates) / 1000, min=100)
