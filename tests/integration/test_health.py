from __future__ import annotations

import os

import pytest
from typer.testing import CliRunner

from hillab.cli import app
from hillab.home import Config, HealthConfig
from hillab.plan.compile import Filters
from hillab.records.index import Index
from hillab.records.writer import ResultsTree
from hillab.sched.engine import Engine, RunRequest
from hillab.sched.state import SchedState
from hillab.station.drivers.fake import FakeBoard
from tests.conftest import FIXTURES


def run(project, home, fake_lab, config=None, **kw):
    engine = Engine(home, config or Config(), inventory=fake_lab, index=Index(home.index_location))
    return engine.execute(engine.prepare(RunRequest(plan_root=project, **kw))), engine


def job(record, prefix):
    return next(j for j in record.jobs if j.key.startswith(prefix))


def test_idle_canary_catches_bad_station_before_the_job(project, home, fake_lab):
    FakeBoard("nrf-a").update(plugged=False)
    record, engine = run(project, home, fake_lab, filters=Filters(kinds=["hardware"]))
    hw = job(record, "test:smoke:hw")
    # the job never ran on nrf-a: its only attempt was on nrf-b
    assert hw.status == "passed" and hw.attempts == 1 and hw.station_id == "fake-bench/nrf-b"
    assert engine.stations.state("fake-bench/nrf-a") in ("suspect", "quarantined")


def test_image_that_never_boots_is_a_code_failure(project, home, fake_lab):
    # the app image prints garbage instead of the banner on every board; canaries still pass
    for b in ("nrf-a", "nrf-b"):
        FakeBoard(b).update(banner="\x00garbage", boot_lines=[])
    cfg = Config(health=HealthConfig(canary_idle=None))
    record, engine = run(project, home, fake_lab, config=cfg, filters=Filters(kinds=["hardware"]))
    hw = job(record, "test:smoke:hw")
    assert hw.status == "failed", (hw.status, hw.reason, hw.diagnoses)
    assert "boot_failure_confirmed" in hw.diagnoses
    assert record.outcome == "failed"
    assert {engine.stations.state(s) for s in ("fake-bench/nrf-a", "fake-bench/nrf-b")} == {"ready"}


@pytest.mark.parametrize("without", [("nrf-a", "nrf-b"), ("nrf-b",)], ids=["none", "one of two"])
@pytest.mark.parametrize(
    "fault",
    [{"banner": "\x00garbage", "boot_lines": []}, {"responses": {}}],
    ids=["never boots", "hangs"],
)
def test_without_a_canary_the_code_is_not_blamed(project, home, fake_lab, without, fault):
    """Issue 239: a station with no canary was taken to have passed it."""
    for b in ("nrf-a", "nrf-b"):
        FakeBoard(b).update(**fault)
    for name in without:
        fake_lab.get(f"fake-bench/{name}").canary = None
    cfg = Config(health=HealthConfig(canary_idle=None))
    record, engine = run(project, home, fake_lab, config=cfg, filters=Filters(kinds=["hardware"]))
    hw = job(record, "test:smoke:hw")
    assert hw.status == "broken" and hw.attempts == 2, (hw.status, hw.reason, hw.diagnoses)
    assert not {"boot_failure_confirmed", "hang_confirmed"} & set(hw.diagnoses)
    named = ", ".join(f"fake-bench/{n}" for n in without)
    assert hw.reason == f"can't tell the board from the firmware: no canary on {named}"
    assert record.outcome == "incomplete"
    # the first one had time to come back: having no canary doesn't keep a station out
    if "nrf-a" in without:
        assert engine.stations.state("fake-bench/nrf-a") == "ready"


def test_quarantine_notifies_and_requalify_restores(project, home, fake_lab, tmp_path):
    marker = tmp_path / "notified"
    said = "%HILLAB_STATION% %HILLAB_EVENT%" if os.name == "nt" else "$HILLAB_STATION $HILLAB_EVENT"
    home.config_path.write_text(
        f"health:\n  canary_idle: null\n  notify_command: 'echo {said} >> {marker}'\n"
    )
    FakeBoard("nrf-a").update(console_silent=True)  # boots, says nothing: canaries fail
    record, engine = run(
        project,
        home,
        fake_lab,
        config=home.config(),
        filters=Filters(kinds=["hardware"]),
        station="nrf-a",
    )
    assert job(record, "test:smoke:hw").status in ("broken", "failed")
    assert engine.stations.state("fake-bench/nrf-a") == "quarantined"
    assert "fake-bench/nrf-a quarantined" in marker.read_text()

    runner = CliRunner()
    inv = str(FIXTURES / "fake_lab")
    r = runner.invoke(app, ["lab", "requalify", "nrf-a", "-i", inv, "--home", str(home.root)])
    assert r.exit_code == 1 and "still quarantined" in r.output
    FakeBoard("nrf-a").update(console_silent=False)
    r = runner.invoke(app, ["lab", "requalify", "nrf-a", "-i", inv, "--home", str(home.root)])
    assert r.exit_code == 0, r.output
    assert (
        SchedState(Index(home.index_location)).station_states()["fake-bench/nrf-a"]["state"]
        == "ready"
    )


def test_health_threshold_quarantines(tmp_path, fake_lab):
    from hillab.records.models import DiagnosisRecord, TestRecord
    from hillab.sched.stations import StationBook

    book = StationBook(
        fake_lab,
        tmp_path / "locks",
        quarantine_min_jobs=3,
        quarantine_threshold=0.5,
        ewma_alpha=0.5,
    )
    sid = "fake-bench/nrf-a"
    bad = TestRecord(
        test_id="x",
        job_id="j",
        run_id="r",
        status="broken",
        started_at="t",
        diagnoses=[DiagnosisRecord(code="device_gone", kind="station")],
    )
    states = []
    for _ in range(3):
        assert book.acquire(sid, "j", allow_states={"ready", "suspect"})
        states.append(book.report_job(sid, bad, teardown_ok=True))
        book.release(sid)
    assert states[-1] == "quarantined"


@pytest.mark.posix_only
def test_daemon_requalify_endpoint(home, fake_lab):
    from hillab.sched.client import DaemonClient
    from hillab.sched.daemon import Daemon

    d = Daemon(home, Config(), fake_lab, poll=False)
    d.start()
    try:
        d.stations.set_state("fake-bench/nrf-b", "canary_fail_twice", "test")
        res = DaemonClient(home).post("/stations/fake-bench~nrf-b/requalify", {})
        assert res["ok"] and res["state"] == "ready"
        assert len(res["cycles"]) == 3  # the config's requalify_cycles
        # `lab requalify --cycles` reaches the daemon (it was dropped: the bench ran 3)
        res = DaemonClient(home).post("/stations/fake-bench~nrf-b/requalify", {"cycles": 1})
        assert res["ok"] and len(res["cycles"]) == 1
    finally:
        d.stop()


def test_requalify_leaves_a_ready_station_ready(home, fake_lab):
    runner = CliRunner()
    inv = str(FIXTURES / "fake_lab")
    r = runner.invoke(app, ["lab", "requalify", "nrf-a", "-i", inv, "--home", str(home.root)])
    assert r.exit_code == 0, r.output
    assert "now ready" in r.output
    assert (
        SchedState(Index(home.index_location)).station_states()["fake-bench/nrf-a"]["state"]
        == "ready"
    )


def test_board_that_goes_silent_mid_test_is_retried_on_the_sibling(project, home, fake_lab):
    """Bench finding: an nRF target went silent mid-test while its J-Link stayed connected, and
    the job was reported failed. Silence is ambiguous, so it's a station problem first."""
    FakeBoard("nrf-a").update(responses={})  # nrf-a stops answering; nrf-b is fine
    cfg = Config(health=HealthConfig(canary_idle=None))
    record, _ = run(project, home, fake_lab, config=cfg, filters=Filters(kinds=["hardware"]))
    hw = job(record, "test:smoke:hw")
    assert hw.status == "passed" and hw.station_id == "fake-bench/nrf-b", (hw.status, hw.diagnoses)
    assert record.outcome == "passed"
    tree = ResultsTree(home.results)
    attempts = [
        tree.read_record(p) for p in home.results.glob("runs/*/jobs/*/attempts/*/record.json")
    ]
    on_a = [
        a for a in attempts if a.station_id == "fake-bench/nrf-a" and a.test_id.endswith("/smoke")
    ]
    assert on_a, "the engine picks nrf-a first (by id); the scenario needs that"
    for a in on_a:  # the attempt on the silent board was a station problem, not the code
        assert a.status == "broken"
        assert [(d.code, d.kind) for d in a.diagnoses] == [("console_went_silent", "station")]


def test_firmware_that_hangs_everywhere_is_a_code_failure(project, home, fake_lab):
    for b in ("nrf-a", "nrf-b"):
        FakeBoard(b).update(responses={})  # the app never answers ping; canaries still pass
    cfg = Config(health=HealthConfig(canary_idle=None))
    record, engine = run(project, home, fake_lab, config=cfg, filters=Filters(kinds=["hardware"]))
    hw = job(record, "test:smoke:hw")
    assert hw.status == "failed", (hw.status, hw.reason, hw.diagnoses)
    assert "hang_confirmed" in hw.diagnoses
    assert {engine.stations.state(s) for s in ("fake-bench/nrf-a", "fake-bench/nrf-b")} == {"ready"}


def test_firmware_that_answers_wrongly_fails_at_once(project, home, fake_lab):
    for b in ("nrf-a", "nrf-b"):
        FakeBoard(b).update(responses={"ping": "error: unknown command"})
    record, _ = run(project, home, fake_lab, filters=Filters(kinds=["hardware"]))
    hw = job(record, "test:smoke:hw")
    assert hw.status == "failed" and hw.attempts == 1 and "expect_timeout" in hw.diagnoses


def test_a_canary_the_link_failed_does_not_count_against_the_board(home, fake_lab, monkeypatch):
    """Bench finding: an agent restart mid-canary (its SIGTERM killed the flash tool) and a
    protocol cutover (agent unreachable) each quarantined a healthy board. Such a failure
    leaves the station as it was; a real failure still counts."""
    from hillab.sched import health
    from hillab.sched.health import HealthKeeper
    from hillab.sched.stations import StationBook
    from hillab.station.canary import CanaryResult

    book = StationBook(fake_lab, home.locks)
    keeper = HealthKeeper(book, fake_lab, home, HealthConfig())
    sid = "fake-bench/nrf-a"
    book.set_state(sid, "station_diagnosis", "agent pi unreachable")
    assert book.state(sid) == "suspect"
    # station_busy: a lease from before an outage still held it on the agent (bench, Dec 16)
    for code in ("agent_unreachable", "agent_stopping", "station_busy", "tool_killed"):
        monkeypatch.setattr(
            health, "run_canary", lambda *a, c=code, **k: CanaryResult(False, c, 1.0, c)
        )
        keeper.background_canary(sid)
        assert book.state(sid) == "suspect"
    book.set_state(sid, "canary_fail_twice", "for the requalify below")
    assert book.state(sid) == "quarantined"
    r = keeper.requalify(sid, 1)
    assert not r.ok and book.state(sid) == "quarantined"  # no verdict on the board
    book.set_state(sid, "requalify_pass", "reset")
    book.set_state(sid, "station_diagnosis", "suspect again")
    monkeypatch.setattr(
        health,
        "run_canary",
        lambda *a, **k: CanaryResult(False, "no banner", 1.0, "expect_timeout"),
    )
    keeper.background_canary(sid)
    assert book.state(sid) == "quarantined"  # the board's own failure still counts


def test_an_unplugged_board_is_suspect_until_it_is_back(project, home, fake_lab):
    """The cable-pull drill on the fake lab: the job is broken, and the station waits, suspect,
    for its board instead of being quarantined; once it's back, its canary returns it."""
    FakeBoard("nrf-a").update(plugged=False)
    cfg = Config(health=HealthConfig(canary_idle=None))
    record, engine = run(
        project, home, fake_lab, config=cfg, filters=Filters(kinds=["hardware"]), station="nrf-a"
    )
    assert job(record, "test:smoke:hw").status == "broken"
    sid = "fake-bench/nrf-a"
    assert engine.stations.state(sid) == "suspect"
    FakeBoard("nrf-a").update(plugged=True)
    assert engine.health is not None
    engine.health._link_wait.pop(sid, None)
    engine.health.background_canary(sid)
    assert engine.stations.state(sid) == "ready"


def test_a_canary_that_finds_no_board_waits_for_it(home, fake_lab, monkeypatch):
    """Bench finding: a cable pulled mid-test quarantined an nRF54L15 DK, whose teardown canary
    ran with the cable still out. A canary that finds no board leaves the station suspect,
    uncounted, from any state, until a canary finds the board again."""
    from hillab.sched import health
    from hillab.sched.health import HealthKeeper
    from hillab.sched.stations import StationBook
    from hillab.station.canary import CanaryResult

    gone = CanaryResult(False, "open: serial port usb:1#1 does not exist", 0.1, "device_gone")
    book = StationBook(fake_lab, home.locks)
    keeper = HealthKeeper(book, fake_lab, home, HealthConfig())
    sid = "fake-bench/nrf-a"
    monkeypatch.setattr(health, "run_canary", lambda *a, **k: gone)
    assert book.acquire(sid, "job-1")
    keeper.teardown_reflash(sid)  # a ready (here leased) station whose board is gone
    book.release(sid)
    assert book.state(sid) == "suspect"
    assert keeper.link_down(sid)  # no job waits for it
    for _ in range(3):
        keeper._link_wait.pop(sid, None)
        keeper.background_canary(sid)
        assert book.state(sid) == "suspect"
    assert book.info[sid].canary_failures == 0
    book.set_state(sid, "canary_fail_twice", "for the requalify below")
    assert not keeper.requalify(sid, 1).ok and book.state(sid) == "quarantined"  # no verdict
    book.set_state(sid, "requalify_pass", "reset")
    book.set_state(sid, "station_diagnosis", "suspect again")
    monkeypatch.setattr(health, "run_canary", lambda *a, **k: CanaryResult(True, "ok", 0.1))
    keeper._link_wait.pop(sid, None)
    keeper.background_canary(sid)  # the cable is back
    assert book.state(sid) == "ready"


def test_announced_station_states_go_to_on_station(home, fake_lab):
    from hillab.sched.health import HealthKeeper
    from hillab.sched.stations import StationBook

    seen: list[tuple[str, str, str]] = []
    book = StationBook(fake_lab, home.locks)
    HealthKeeper(book, fake_lab, home, HealthConfig(), on_station=lambda *a: seen.append(a))
    sid = "fake-bench/nrf-a"
    book.set_state(sid, "station_diagnosis", "usb gone")
    book.set_state(sid, "canary_fail_twice", "no banner")
    book.set_state(sid, "drain", "by lab-lead")
    assert [s for _, s, _ in seen] == ["suspect", "quarantined", "drained"]
    assert seen[0] == (sid, "suspect", "usb gone")


def test_an_agent_stopping_marks_a_failed_canary_as_the_stops(fake_lab, tmp_path):
    from tests.helpers.agent import loopback_agent

    with loopback_agent(fake_lab, tmp_path / "lb") as lb:
        FakeBoard("nrf-a").update(console_silent=True)  # fails, as a killed flash tool would
        assert lb.agent.canary("fake-bench/nrf-a")["code"] == "expect_timeout"
        lb.agent.stopping.set()
        res = lb.agent.canary("fake-bench/nrf-a")
        assert res["code"] == "agent_stopping" and "stopped during the canary" in res["message"]
