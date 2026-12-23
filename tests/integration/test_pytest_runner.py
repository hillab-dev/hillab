"""The pytest runner: tests written in pytest, on the fake lab and on (fake) QEMU, their results
as test records with the test kit's rules for measurements, limits and diagnoses."""

from __future__ import annotations

from pathlib import Path

import pytest

from hillab.plan.compile import Filters
from hillab.records.writer import ResultsTree
from hillab.sched.engine import Engine, RunRequest
from hillab.station.inventory import Inventory
from tests.integration.test_remote import no_idle_canary

FIXTURES = Path(__file__).parents[1] / "fixtures"

BOARD_TESTS = """\
import pytest


@pytest.fixture(scope="module")
def booted(dut, hillab):
    dut.power.cycle()
    dut.flash(hillab.artifact)
    dut.console.expect("app ready", timeout="5s")
    yield dut
    dut.power.off()


def test_ping(booted):
    booted.console.send("ping\\n")
    booted.console.expect("pong", timeout="5s")


def test_loop(booted, hillab):
    hillab.measure("loop_time", "3ms", "ms", max="10ms")
    hillab.attach("note.txt", "hello")


@pytest.mark.skip(reason="no radio on this board")
def test_radio(dut):
    pass


def test_wrong(booted):
    reply = "pnog"
    assert reply == "pong"


@pytest.fixture
def helper():
    raise RuntimeError("helper misconfigured")


def test_uses_helper(helper):
    pass
"""


FIXTURE_TESTS = """\
import time


def test_told(params, measure):
    measure("baud", params["baud"])
    for ch, v in ((11, -61), (26, -70)):
        measure("rssi", v, "dBm", min=-90, dims={"channel": ch})


def test_watched(monitor, node):
    assert node("dut") is not None
    with monitor("vbus", lambda: 5.0, every="10ms", unit="V", min=4.75, max=5.25):
        time.sleep(0.1)


def test_parts(subtest, measure):
    with subtest("wifi"):
        assert 1 + 1 == 3, "wifi is down"
    with subtest("ble"):
        with subtest("adv"):
            measure("adv_ms", "100ms", "ms", max="200ms")  # bare numbers are SI
    measure("after", 1)  # the test went on


def test_parts_broken(subtest):
    with subtest("radio"):
        raise RuntimeError("helper misconfigured")


def test_collected(hillab):
    # what unity.run records: the cases a test collected itself, under its own case
    from hillab.records.models import CaseRecord

    hillab.add_cases(
        "unity", [CaseRecord(name="crc_ok", status="passed"), CaseRecord(name="crc_bad", status="failed")]
    )


def test_sagging(monitor):
    with monitor("vbus", lambda: 4.2, every="10ms", unit="V", min=4.75):
        time.sleep(0.05)
"""


def entry(
    tid: str, k: str, provider: str = "hw", limits: str = "", file: str = "test_board.py"
) -> str:
    variant = (
        "emu: { provider: qemu }"
        if provider == "emu"
        else "hw: { provider: lab, requires: { board: nrf52840dk } }"
    )
    return (
        f"  - id: {tid}\n"
        "    build: app\n"
        "    runner: pytest\n"
        f"    entry: tests/pt/{file}\n"
        f'    args: ["-k", "{k}"]\n'
        "    retries: 0\n"
        f"    variants:\n      {variant}\n" + limits
    )


TESTS = {
    "pt-ok": entry("pt-ok", "ping or loop or radio"),
    "pt-limit": entry("pt-limit", "loop", limits="    limits:\n      loop_time: { max: 1ms }\n"),
    "pt-wrong": entry("pt-wrong", "wrong"),
    "pt-helper": entry("pt-helper", "helper"),
    "pt-none": entry("pt-none", "nothing_matches"),
    "pt-emu": entry("pt-emu", "ping", provider="emu"),
    "pt-fixtures": entry("pt-fixtures", "told or watched or collected", file="test_fixtures.py")
    + "    params: { baud: 115200 }\n",
    "pt-subtests": entry("pt-subtests", "test_parts and not broken", file="test_fixtures.py"),
    "pt-subbroken": entry("pt-subbroken", "parts_broken", file="test_fixtures.py"),
    "pt-sagging": entry("pt-sagging", "sagging", file="test_fixtures.py"),
}


@pytest.fixture
def local_lab(fake_lab):
    return Inventory.load(FIXTURES / "fake_lab")


@pytest.fixture
def records(project, home, local_lab):
    (project / "tests" / "pt").mkdir()
    (project / "tests" / "pt" / "test_board.py").write_text(BOARD_TESTS)
    (project / "tests" / "pt" / "test_fixtures.py").write_text(FIXTURE_TESTS)
    plan = project / "hillab.yaml"
    plan.write_text(plan.read_text().replace("tests:\n", "tests:\n" + "".join(TESTS.values()), 1))
    engine = Engine(home, no_idle_canary(), inventory=local_lab)
    run = engine.execute(
        engine.prepare(RunRequest(plan_root=project, filters=Filters(tests=list(TESTS))))
    )
    tree = ResultsTree(home.results)
    recs = [tree.read_record(p) for p in tree.records(run.run_id)]
    return {r.test_id.split("/")[-1]: r for r in recs if r.kind == "test"}


def check_pytest_tests_become_records(records):
    ok = records["pt-ok"]
    assert ok.status == "passed", (ok.status, ok.diagnoses, ok.message)
    assert ok.dut_id
    phases = {p.name: p for p in ok.phases}
    assert set(phases) == {
        "test_board.py::test_ping",
        "test_board.py::test_loop",
        "test_board.py::test_radio",
    }
    assert phases["test_board.py::test_radio"].result == "skip"
    assert "no radio" in (phases["test_board.py::test_radio"].message or "")
    m = ok.measurement("test_board.py::test_loop", "loop_time")
    assert m is not None and m.value == pytest.approx(0.003) and m.outcome == "pass"
    assert m.limit_source == "test"
    loop = phases["test_board.py::test_loop"]
    assert any(a.endswith("attachments/test_board.py_test_loop/note.txt") for a in loop.attachments)
    [group] = ok.cases
    assert group.name == "test_board.py"
    assert {c.name: c.status for c in group.children} == {
        "test_ping": "passed",
        "test_loop": "passed",
        "test_radio": "skipped",
    }
    assert "attachments/pytest.log" in ok.attachments


def check_plan_limits_apply(records):
    rec = records["pt-limit"]
    assert rec.status == "failed"
    assert [(d.code, d.kind) for d in rec.diagnoses] == [("limit_exceeded", "code")]
    m = rec.measurement("test_board.py::test_loop", "loop_time")
    assert m is not None and m.limit_source == "plan" and m.outcome == "fail"


def check_an_assert_is_the_codes_fault(records):
    rec = records["pt-wrong"]
    assert rec.status == "failed"
    [d] = rec.diagnoses
    assert (d.code, d.kind) == ("assertion_failed", "code")
    assert "'pnog' == 'pong'" in d.message, d.message


def check_a_fixture_error_is_the_tests_fault(records):
    rec = records["pt-helper"]
    assert rec.status == "broken"
    [d] = rec.diagnoses
    assert (d.code, d.kind) == ("test_error", "test")
    assert "helper misconfigured" in d.message


def check_nothing_selected_is_broken(records):
    rec = records["pt-none"]
    assert rec.status == "broken"
    assert [d.code for d in rec.diagnoses] == ["no_tests"]


def check_pytest_on_qemu(records):
    rec = records["pt-emu"]
    assert rec.status == "passed", (rec.status, rec.diagnoses, rec.message)
    assert [p.name for p in rec.phases] == ["test_board.py::test_ping"]


def check_the_fixtures(records):
    rec = records["pt-fixtures"]
    assert rec.status == "passed", (rec.status, rec.diagnoses, rec.message)
    assert rec.params == {"baud": 115200}
    baud = rec.measurement("test_fixtures.py::test_told", "baud")
    assert baud is not None and baud.value == 115200
    rssi = rec.measurement("test_fixtures.py::test_told", "rssi")
    assert rssi is not None and rssi.dimensions == ["channel"]
    assert [(p.at, p.value, p.outcome) for p in rssi.points] == [
        ({"channel": 11}, -61, "pass"),
        ({"channel": 26}, -70, "pass"),
    ]
    vbus = rec.measurement("test_fixtures.py::test_watched", "vbus")
    assert vbus is not None and vbus.outcome == "pass" and (vbus.samples or 0) >= 3
    assert vbus.series and vbus.series.endswith("vbus.csv")
    [watched] = [p for p in rec.phases if p.name == "test_fixtures.py::test_watched"]
    assert list(watched.series_started_at) == [vbus.series]
    collected = next(c for c in rec.cases[0].children if c.name == "test_collected")
    [unity] = collected.children
    assert unity.name == "unity"
    assert [(c.name, c.status) for c in unity.children] == [
        ("crc_ok", "passed"),
        ("crc_bad", "failed"),
    ]
    told = next(c for c in rec.cases[0].children if c.name == "test_told")
    assert told.children == []  # one test's cases don't leak into the next


def check_a_failing_subtest_fails_the_test_which_goes_on(records):
    rec = records["pt-subtests"]
    assert rec.status == "failed", (rec.diagnoses, rec.message)
    [d] = rec.diagnoses
    assert (d.code, d.kind) == ("assertion_failed", "code")
    assert d.message.startswith("subtest wifi: wifi is down"), d.message
    assert rec.measurement("test_fixtures.py::test_parts", "after") is not None
    [group] = rec.cases
    [case] = group.children
    assert case.status == "failed"
    assert [(c.name, c.status) for c in case.children] == [("wifi", "failed"), ("ble", "passed")]
    assert [(c.name, c.status) for c in case.children[1].children] == [("adv", "passed")]
    assert rec.message and "subtest wifi: wifi is down" in rec.message


def check_a_subtests_test_error_is_broken(records):
    rec = records["pt-subbroken"]
    assert rec.status == "broken"
    [d] = rec.diagnoses
    assert (d.code, d.kind) == ("test_error", "test")
    assert d.message.startswith("subtest radio: RuntimeError: helper misconfigured")
    assert rec.cases[0].children[0].status == "broken"


def check_a_monitor_out_of_limits_fails(records):
    rec = records["pt-sagging"]
    assert rec.status == "failed"
    assert [(d.code, d.kind) for d in rec.diagnoses] == [("limit_exceeded", "code")]
    vbus = rec.measurement("test_fixtures.py::test_sagging", "vbus")
    assert vbus is not None and vbus.outcome == "fail"


def test_pytest_runner(records):
    """One run of them all (each needs a build and a lease); a check per behaviour."""
    check_pytest_tests_become_records(records)
    check_plan_limits_apply(records)
    check_an_assert_is_the_codes_fault(records)
    check_a_fixture_error_is_the_tests_fault(records)
    check_nothing_selected_is_broken(records)
    check_pytest_on_qemu(records)
    check_the_fixtures(records)
    check_a_failing_subtest_fails_the_test_which_goes_on(records)
    check_a_subtests_test_error_is_broken(records)
    check_a_monitor_out_of_limits_fails(records)
