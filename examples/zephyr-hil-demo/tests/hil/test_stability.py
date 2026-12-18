"""Stability: the shell keeps answering for a sustained stretch (a ping every 100 ms for ~20 s).

Also the test the automated unplug drill (tests/bench/power_drill.py) cuts power during: it pings
long enough to be interrupted mid-test, which a smoke test's few hundred ms are not.
"""

import time

ROUNDS = 200
INTERVAL_S = 0.1
# A reply normally takes about 0.3 s. Switching power on another port of the same USB hub can
# hold the console up for over 2 s, so a late reply isn't a lost one until 5 s.
REPLY_TIMEOUT = "5s"


def test_sustained_ping(booted_from_banner, measure):
    con = booted_from_banner.console
    pongs = 0
    for _ in range(ROUNDS):
        con.send(b"ping\r\n")
        con.expect("pong", timeout=REPLY_TIMEOUT)
        pongs += 1
        time.sleep(INTERVAL_S)
    measure("pongs", pongs, equals=ROUNDS)
