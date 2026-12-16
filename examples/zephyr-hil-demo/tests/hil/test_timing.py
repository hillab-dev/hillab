"""Timing: shell round-trip latency with limits, and the GPIO loopback on hardware.

A bare number is in SI base units: the round trips are seconds, shown in ms against the limits.
The plan's ``limits: ping_rtt_p50`` replaces the limit written here.
"""

import statistics

ROUNDS = 20


def test_ping_rtt(booted, measure, attach):
    # The board's round trip: when "ping" went out to when "pong" came in, both stamped where the
    # serial port is. Timing it with the test's clock would add the network (and the console's
    # playout delay) when the station is behind an agent.
    con = booted.console
    samples = []
    for _ in range(ROUNDS):
        con.send(b"ping\r\n")
        con.expect("pong", timeout="2s")
        samples.append(con.matched_at - con.sent_at)
    attach("rtt.csv", "seconds\n" + "\n".join(f"{s:.6f}" for s in samples))
    measure("ping_rtt_p50", statistics.median(samples), "ms", max="50ms")
    measure("ping_rtt_max", max(samples), "ms", max="200ms", marginal_max="100ms")


def test_gpio_loopback(booted, measure):
    booted.console.send(b"loopback\r\n")
    m = booted.console.expect(r"loopback (ok|fail[^\r\n]*|unsupported)", timeout="3s")
    measure("loopback", m.group(1), equals="ok")
