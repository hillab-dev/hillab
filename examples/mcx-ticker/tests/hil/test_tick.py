"""The firmware ticks every 500 ms: time ten ticks on the console."""


def test_tick_period(booted, measure):
    con = booted.console
    # time from when each line arrived, not from when expect() returned: the first tick may
    # already be waiting in the buffer when the flash returns
    con.expect(r"tick \d+", timeout="5s")
    t0 = con.matched_at
    for _ in range(10):
        con.expect(r"tick \d+", timeout="5s")
    measure("tick_period", (con.matched_at - t0) / 10, "s", min="0.49s", max="0.51s")
