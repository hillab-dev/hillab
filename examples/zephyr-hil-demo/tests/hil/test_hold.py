"""Hold: the stability test's ping, kept up for 3 minutes.

The guided bench drills (tests/bench/unplug_guided.py, net_drill_guided.py) interrupt this one:
long enough to walk to the bench and pull a cable after being told to.
"""

import time

HOLD_S = 180  # by the clock, not a count of pings: a round trip through a remote agent's
# console is ~0.3 s longer than on a local bench
INTERVAL_S = 0.1


def test_held_ping(booted_from_banner, jigworks, measure):
    con = booted_from_banner.console
    pongs = 0
    end = jigworks.clock() + HOLD_S
    while jigworks.clock() < end:
        con.send(b"ping\r\n")
        con.expect("pong", timeout="2s")
        pongs += 1
        time.sleep(INTERVAL_S)
    measure("pongs", pongs, min=100)
