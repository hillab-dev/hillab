"""Times that refuse to mix clocks (util/hosttime.py)."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from hillab.util.hostos import clock_id
from hillab.util.hosttime import ClockMismatch, HostTime, here, on_clock


def _gpio(at: float, host: str) -> HostTime:
    return HostTime(at, host, host, at=at)


def _console(at: float, host: str, offset: float) -> HostTime:
    """A remote console's time: replayed on the test's timeline."""
    return HostTime(at + offset, host, host, at=at, local=True)


def test_times_from_one_host_subtract_to_a_plain_float():
    d = _gpio(5.5, "pi1") - _gpio(5.0, "pi1")
    assert d == 0.5 and type(d) is float
    assert _gpio(5.0, "pi1") < _gpio(5.5, "pi1")
    # two consoles, each with its own offset, and a gpio edge: the host's own times count
    assert _console(5.5, "pi1", 100.3) - _console(5.0, "pi1", 100.1) == 0.5
    assert _console(5.5, "pi1", 100.3) - _gpio(5.0, "pi1") == 0.5


@pytest.mark.parametrize(
    "mix",
    [
        lambda a, b: a - b,
        lambda a, b: a < b,
        lambda a, b: a >= b,
        lambda a, b: max(a, b),
    ],
)
def test_times_from_two_hosts_do_not_mix(mix):
    with pytest.raises(ClockMismatch, match=r"pi1 and pi2|pi2 and pi1"):
        mix(_gpio(5.0, "pi1"), _gpio(5.5, "pi2"))
    with pytest.raises(ClockMismatch):
        mix(_console(5.0, "pi1", 100), _console(5.5, "pi2", 100))
    # a board on the test's own host and one behind an agent are two hosts too
    with pytest.raises(ClockMismatch):
        mix(here(), _console(5.5, "pi2", 100))


def test_the_tests_clock_goes_with_consoles_but_not_with_a_remote_gpio():
    now = here(test=True)
    con = _console(5.0, "pi1", float(now) - 4.0)  # a second later, on the test's timeline
    assert con - now == pytest.approx(1.0)
    assert here() - now >= 0
    with pytest.raises(ClockMismatch):
        _ = _gpio(5.0, "pi1") - now


def test_arithmetic_with_numbers():
    t = _gpio(5.0, "pi1")
    later = t + 0.5
    assert isinstance(later, HostTime) and later - t == 0.5
    assert type(t - 1.0) is float and t - 1.0 == 4.0
    assert 6.0 - t == 1.0 and t / 2 == 2.5 and t > 4
    assert json.dumps({"t": t}) == '{"t": 5.0}'


def test_text_without_a_host_time_still_compares_within_its_console():
    # what an agent sends first, the backlog, has no time of its own
    backlog = HostTime(100.0, "pi1", "pi1", local=True)
    assert _console(5.0, "pi1", 96.0) - backlog == 1.0
    for other in (_gpio(5.0, "pi1"), _console(5.0, "pi2", 96.0)):
        with pytest.raises(ClockMismatch):
            _ = other - backlog


def test_a_time_handed_to_a_driver_must_be_its_hosts():
    assert on_clock(3.0, "pi1", "pi1") == 3.0
    got = on_clock(_console(5.0, "pi1", 100), "pi1", "pi1")
    assert got == 5.0 and type(got) is float
    with pytest.raises(ClockMismatch):
        on_clock(_gpio(5.0, "pi2"), "pi1", "pi1")


def test_every_process_of_a_host_has_its_clock_id():
    code = "from hillab.util.hostos import clock_id; print(clock_id())"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == clock_id()
