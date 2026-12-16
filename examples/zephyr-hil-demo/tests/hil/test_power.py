"""Power: the board's idle current, measured by the station's meter (a PPK2 or INA2xx).

The firmware's ``idle <s>`` command suspends the console UART and sleeps; the meter samples in
the middle of that window. The limits are in jigworks.yaml (``limits: idle_current``), where
review sees them; the ``power`` gate fails a run whose idle current breaks them.
"""

IDLE_S = 4  # the board idles this long...
SETTLE_S = 0.5  # ...the meter starts once the console has stopped...
SAMPLE = "2s"  # ...and samples this long, well inside the window


def test_idle_current(booted, jigworks, measure):
    booted.console.send(f"idle {IDLE_S}\r\n".encode())
    booted.console.expect(f"idle {IDLE_S}s", timeout="2s")
    jigworks.sleep(SETTLE_S)
    series = jigworks.meter.sample(rate="1kHz", duration=SAMPLE)  # attached as meter-1.csv
    measure("idle_current", series.mean(), "uA")
    measure("idle_p99", series.p99(), "uA")
    booted.console.expect("awake", timeout=f"{IDLE_S + 3}s")  # it woke up again
