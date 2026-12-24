"""gpio end to end: a hardware test drives a line and times the board's answer, on a local
station and through a loopback agent (where set/wait_edge run on the agent, D20)."""

from __future__ import annotations

import contextlib
import time
from pathlib import Path

import pytest

from hillab.plan.compile import Filters
from hillab.records.writer import ResultsTree
from hillab.remote import agent as remote_agent
from hillab.sched.engine import Engine, RunRequest
from hillab.station.handle import open_station
from hillab.station.inventory import Inventory
from hillab.util.hosttime import ClockMismatch, here
from tests.helpers.agent import loopback_agent
from tests.integration.test_remote import no_idle_canary

FIXTURES = Path(__file__).parents[1] / "fixtures"


@pytest.fixture
def local_lab(fake_lab):
    return Inventory.load(FIXTURES / "fake_lab")  # never behind the suite's own agent


GPIO_TEST = """\
from hillab import Measurement, measures, phase, test, units


@phase(kind="setup")
def boot(t):
    t.dut.power.cycle()
    t.dut.flash(t.artifact)
    t.dut.console.expect("app ready", timeout="5s")


@phase
@measures(Measurement("response").with_unit(units.MILLISECOND).in_range("1ms", "50ms"))
def button_to_led(t):
    t0 = t.dut.gpio.set("button", 1)
    t1 = t.dut.gpio.wait_edge("led", "rising", timeout="2s")
    t.measure("response", t1 - t0)
    assert t.dut.gpio.get("led") == 1


@phase
def no_answer(t):
    t.dut.gpio.wait_edge("led", "falling", timeout="200ms")


ok = test("gpio-ok", phases=[boot, button_to_led])
silent = test("gpio-silent", phases=[boot, no_answer])
"""


def add_gpio_tests(project: Path) -> None:
    (project / "tests" / "gpio_hw.py").write_text(GPIO_TEST)
    plan = project / "hillab.yaml"
    entries = ""
    for tid, name in (("gpio-ok", "ok"), ("gpio-silent", "silent")):
        entries += (
            f"  - id: {tid}\n"
            "    build: app\n"
            f"    entry: tests/gpio_hw.py:{name}\n"
            "    retries: 0\n"
            "    variants:\n"
            "      hw: { provider: lab, requires: { board: nrf52840dk } }\n"
        )
    plan.write_text(plan.read_text().replace("tests:\n", "tests:\n" + entries, 1))


def run(project, home, inventory):
    engine = Engine(home, no_idle_canary(), inventory=inventory)
    rec = engine.execute(
        engine.prepare(
            RunRequest(
                plan_root=project,
                filters=Filters(kinds=["hardware"], tests=["gpio-ok", "gpio-silent"]),
            )
        )
    )
    tree = ResultsTree(home.results)
    recs = [tree.read_record(p) for p in tree.records(rec.run_id)]
    return {r.test_id.split("/")[-1]: r for r in recs if r.kind == "test"}


def check(recs):
    ok, silent = recs["gpio-ok"], recs["gpio-silent"]
    assert ok.status == "passed", (ok.status, ok.diagnoses, ok.message)
    m = ok.measurement("button_to_led", "response")
    # the fake firmware answers in 5 ms; the rest is how late the runner wakes the echo thread
    assert m is not None and 0.004 < m.value < 0.5, m
    # no edge from the board is the firmware's fault, like a silent expect
    assert silent.status == "failed"
    assert [(d.code, d.kind) for d in silent.diagnoses] == [("edge_timeout", "code")]


@pytest.mark.fine_clock
def test_gpio_on_a_local_station(project, home, local_lab):
    add_gpio_tests(project)
    check(run(project, home, local_lab))


def test_gpio_through_an_agent(project, home, local_lab, tmp_path):
    add_gpio_tests(project)
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        check(run(project, home, lb.inventory))


def test_times_from_two_bench_hosts_do_not_mix(local_lab, tmp_path, monkeypatch):
    # two agents on this machine, each claiming a clock of its own
    clocks = iter(["pi1's", "pi2's"])
    monkeypatch.setattr(remote_agent, "clock_id", lambda: next(clocks))
    with (
        loopback_agent(local_lab, tmp_path / "a", name="pi1") as a,
        loopback_agent(local_lab, tmp_path / "b", name="pi2") as b,
        contextlib.closing(open_station(a.inventory.get("fake-bench/nrf-a"))) as one,
        contextlib.closing(open_station(b.inventory.get("fake-bench/nrf-b"))) as two,
    ):
        t1 = one.dut.gpio.set("button", 1)
        t2 = one.dut.gpio.wait_edge("led", "rising", timeout="2s", after=t1)
        assert 0 < t2 - t1 < 2
        for other in (here(test=True), _sent(two)):
            with pytest.raises(ClockMismatch, match="agent pi1"):
                _ = t2 - other
            with pytest.raises(ClockMismatch):
                one.dut.gpio.wait_edge("led", timeout="1s", after=other)
        with pytest.raises(ClockMismatch, match="same_host"):
            _ = _sent(one) - _sent(two)
        assert _sent(one) - t2 > 0  # a console and a gpio line on one host


def _sent(station) -> float:
    """When a command went out, once the agent has said so."""
    con = station.dut.console
    con.sent_at = None
    con.send("ping\n")
    deadline = time.monotonic() + 5
    while getattr(con.sent_at, "clock", None) != station.lease.clock:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return con.sent_at
