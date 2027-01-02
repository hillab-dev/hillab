"""M5: stations behind `hillab agent` (D18-D20), network faults, local/remote equivalence."""

from __future__ import annotations

import contextlib
import itertools
import threading
import time
from pathlib import Path

import pytest

from hillab.home import Config, HealthConfig
from hillab.plan.compile import Filters
from hillab.records.writer import ResultsTree
from hillab.remote import protocol
from hillab.remote.agent import station_json
from hillab.sched.daemon import Daemon
from hillab.sched.engine import Engine, RunRequest
from hillab.station.drivers.base import DriverError
from hillab.station.drivers.fake import FakeBoard
from hillab.station.handle import open_station
from hillab.station.inventory import Inventory
from tests.conftest import FIXTURES
from tests.helpers.agent import loopback_agent

LOST = 3.0  # seconds without heartbeats before either side gives up (15 s in production)


@pytest.fixture
def short_lost(monkeypatch):
    monkeypatch.setenv("HILLAB_AGENT_LOST_S", str(LOST))  # the test child process
    monkeypatch.setattr(protocol, "LOST_S", LOST)
    monkeypatch.setattr(protocol, "HEARTBEAT_S", LOST / 3)


@pytest.fixture
def local_lab(fake_lab):
    return Inventory.load(FIXTURES / "fake_lab")


def no_idle_canary() -> Config:
    return Config(health=HealthConfig(canary_idle=None))


def run_hw(
    project: Path, home, inventory: Inventory, tests: list[str] | None = None, link_fault=None, **kw
):
    engine = Engine(home, no_idle_canary(), inventory=inventory, link_fault=link_fault)
    filters = Filters(kinds=["hardware"], tests=tests)
    rec = engine.execute(engine.prepare(RunRequest(plan_root=project, filters=filters, **kw)))
    tree = ResultsTree(home.results)
    return rec, [tree.read_record(p) for p in tree.records(rec.run_id)], engine


NETCUT = """\
from pathlib import Path
import os
from hillab import phase, test


@phase(kind="setup")
def boot(t):
    t.dut.power.cycle()
    t.dut.flash(t.artifact)
    t.dut.console.expect("app ready", timeout="5s")


@phase
def wait_for_something(t):
    Path(os.environ["NETCUT_MARK"]).touch()  # the harness cuts the network now
    t.dut.console.expect("never printed", timeout=os.environ.get("NETCUT_EXPECT", "25s"))


test = test("netcut", phases=[boot, wait_for_something])
"""


def add_netcut_test(project: Path) -> None:
    (project / "tests" / "netcut.py").write_text(NETCUT)
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "tests:\n",
            "tests:\n"
            "  - id: netcut\n"
            "    build: app\n"
            "    entry: tests/netcut.py:test\n"
            "    timeout: 60s\n"
            "    retries: 0\n"
            "    variants:\n"
            "      hw: { provider: lab, requires: { board: nrf52840dk } }\n",
            1,
        )
    )


# ------------------------------------------------------------------------ equivalence (criterion 4)
def _shape(rec):
    return {
        "status": rec.status,
        "diagnoses": sorted((d.code, d.kind) for d in rec.diagnoses),
        "phases": [(p.name, p.kind, p.result) for p in rec.phases],
        "measurements": sorted(
            (p.name, m.name, m.outcome, m.unit) for p in rec.phases for m in p.measurements
        ),
        "dut": rec.dut_id,
        "attachments": sorted(
            Path(a).name for a in rec.attachments if not a.endswith("agent-actions.log")
        ),
    }


def test_remote_record_is_equivalent_to_local(project, home, local_lab, tmp_path):
    local, local_recs, _ = run_hw(project, home, local_lab, station="nrf-a")
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        remote, remote_recs, _ = run_hw(project, home, lb.inventory, station="nrf-a")
        assert not lb.agent.leases  # ended, torn down
    assert local.outcome == remote.outcome == "passed"
    by_key = lambda recs: {(r.test_id, r.variant): r for r in recs}  # noqa: E731
    lr, rr = by_key(local_recs), by_key(remote_recs)
    assert lr.keys() == rr.keys()
    for k in lr:
        assert _shape(lr[k]) == _shape(rr[k]), k
        # durations: the network adds round trips, not seconds
        assert rr[k].duration_ms <= lr[k].duration_ms + 3000, (
            k,
            lr[k].duration_ms,
            rr[k].duration_ms,
        )
    hw = next(r for r in remote_recs if r.variant == "hw")
    assert any(a.endswith("agent-actions.log") for a in hw.attachments)
    assert FakeBoard("nrf-a").read()["powered"] is False  # the agent's station teardown


# ------------------------------------------------------------------------ the handle (D20)
def test_driver_errors_cross_the_wire_unchanged(local_lab, tmp_path):
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        st = lb.inventory.get("fake-bench/nrf-a")
        h = open_station(st, attachments=tmp_path / "att")
        try:
            FakeBoard("nrf-a").update(flash_failures=1)
            img = tmp_path / "zephyr.hex"
            img.write_text(":00000001FF\n")
            from hillab.station.drivers.base import FlashImage

            with pytest.raises(DriverError) as e:
                h.dut.flash(FlashImage.from_file(img))
            assert e.value.code == "flash_failed"
            FakeBoard("nrf-a").update(plugged=False)
            from hillab.station.drivers.base import DeviceGone

            with pytest.raises(DeviceGone) as e2:  # the same type as locally
                h.dut.flash(FlashImage.from_file(img))
            assert e2.value.code == "device_gone"
        finally:
            h.close()


def test_guardrail_refuses_before_uploading(local_lab, tmp_path):
    from hillab.station.drivers.base import FlashImage

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        h = open_station(lb.inventory.get("fake-bench/nrf-a"))
        try:
            img = tmp_path / "locked.hex"
            # nRF52 UICR.APPROTECT (0x10001208) = 0x00: debug locked
            img.write_text(":020000041000EA\n:0412080000000000E2\n:00000001FF\n")
            with pytest.raises(DriverError) as e:
                h.dut.flash(FlashImage.from_file(img))
            assert e.value.code == "guardrail_refused"
            assert not any((lb.agent.artifacts).rglob("*")), "nothing uploaded"
        finally:
            h.close()


def test_station_is_locked_on_the_agent_host(local_lab, tmp_path):
    from hillab.station.lock import StationBusy, StationLock

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        h = open_station(lb.inventory.get("fake-bench/nrf-a"))
        with pytest.raises(StationBusy):  # e.g. `hillab lab lease` on the bench host itself
            StationLock(lb.agent.locks, "fake-bench/nrf-a").acquire()
        h.close()
        StationLock(lb.agent.locks, "fake-bench/nrf-a").acquire().release()


def test_canary_runs_on_the_agent(local_lab, tmp_path):
    from hillab.station.canary import run_canary

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        res = run_canary(lb.inventory.get("fake-bench/nrf-a"), tmp_path / "c")
        assert res.ok, res.message
        assert "fake.flash ok" in (tmp_path / "c" / "driver-actions.log").read_text()


def test_lab_check_runs_a_remote_stations_canary(local_lab, tmp_path):
    # The check's own lease ends before the canary: the agent runs the canary under a lease of
    # its own, and used to find the station locked by the check's.
    from typer.testing import CliRunner

    from hillab.cli import app

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        r = CliRunner().invoke(
            app,
            [
                "lab",
                "check",
                "fake-bench/nrf-a",
                "--no-wiring",
                "-i",
                str(lb.inventory_dir),
                "--home",
                str(tmp_path / "home"),
            ],
        )
        assert r.exit_code == 0, r.output
        assert "canary:" in r.output and "lock" not in r.output


# ------------------------------------------------------------------------ network faults (criterion 5)
def test_network_cut_mid_test_is_broken_never_failed(
    project, home, local_lab, tmp_path, short_lost, monkeypatch
):
    add_netcut_test(project)
    mark = tmp_path / "netcut.mark"
    monkeypatch.setenv("NETCUT_MARK", str(mark))
    with loopback_agent(local_lab, tmp_path / "lb", lost_s=LOST, faults=True) as lb:
        assert lb.net is not None

        def cut() -> None:
            while not mark.exists():
                time.sleep(0.05)
            lb.net.set("blackhole")  # the cable is pulled: nothing arrives, nothing is closed

        threading.Thread(target=cut, daemon=True).start()
        faults: list[str] = []
        rec, recs, engine = run_hw(
            project, home, lb.inventory, station="nrf-a", tests=["netcut"], link_fault=faults.append
        )
        hw = next(r for r in recs if r.test_id.endswith("/netcut"))
        assert hw.status == "broken", (hw.status, hw.diagnoses)
        assert [(d.code, d.kind) for d in hw.diagnoses if d.kind == "station"] and any(
            d.code == "agent_unreachable" for d in hw.diagnoses
        ), hw.diagnoses
        assert rec.outcome == "incomplete"
        # the test's own wait, not the whole run: teardown and the canary after it take their own
        # time against a dead link, and longer on a slow host
        waited = next(p for p in hw.phases if p.name == "wait_for_something").duration_ms / 1000
        assert waited < 20, f"gave up after {waited:.0f}s, not after LOST_S"  # its expect: 25 s
        # decision 0024: the link's fault is the agent's, never the board's
        assert {d.scope for d in hw.diagnoses if d.code == "agent_unreachable"} == {"link"}
        assert faults and set(faults) == {lb.agent.name}
        assert engine.stations.info["fake-bench/nrf-a"].health == 0.0, [
            (d.code, d.scope, d.message[:80]) for d in hw.diagnoses
        ]
        # D19: the agent tore the station down on its own once the heartbeats stopped
        deadline = time.monotonic() + LOST * 3
        # the lease is dropped first, then torn down: wait for the power-off itself
        while (
            lb.agent.leases or FakeBoard("nrf-a").read()["powered"]
        ) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not lb.agent.leases
        assert FakeBoard("nrf-a").read()["powered"] is False


def test_a_network_blip_shorter_than_lost_s_is_broken_never_failed(
    project, home, local_lab, tmp_path, short_lost, monkeypatch
):
    # The Orange Pi drill: the cable is out for a few seconds, the lease survives, but an expect
    # with a short timeout runs out while the console is held up. That is the network's fault.
    add_netcut_test(project)
    mark = tmp_path / "netcut.mark"
    monkeypatch.setenv("NETCUT_MARK", str(mark))
    monkeypatch.setenv("NETCUT_EXPECT", "1s")
    with loopback_agent(local_lab, tmp_path / "lb", lost_s=LOST, faults=True) as lb:
        assert lb.net is not None

        def blip() -> None:
            while not mark.exists():
                time.sleep(0.05)
            lb.net.set("blackhole")
            time.sleep(LOST * 0.6)  # back before either side gives up
            lb.net.set("ok")

        threading.Thread(target=blip, daemon=True).start()
        _, recs, _ = run_hw(project, home, lb.inventory, station="nrf-a", tests=["netcut"])
        hw = next(r for r in recs if r.test_id.endswith("/netcut"))
        assert hw.status == "broken", (hw.status, hw.diagnoses)
        assert any(d.code == "agent_unreachable" and d.kind == "station" for d in hw.diagnoses)


def test_a_quiet_board_on_a_healthy_link_is_not_blamed_on_the_network(
    project, home, local_lab, tmp_path, monkeypatch
):
    add_netcut_test(project)
    monkeypatch.setenv("NETCUT_MARK", str(tmp_path / "netcut.mark"))
    monkeypatch.setenv("NETCUT_EXPECT", "1s")
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        _, recs, _ = run_hw(project, home, lb.inventory, station="nrf-a", tests=["netcut"])
        hw = next(r for r in recs if r.test_id.endswith("/netcut"))
        # (a silent console is a station problem of its own: console_went_silent)
        assert hw.diagnoses and not any(d.code == "agent_unreachable" for d in hw.diagnoses)


def test_agent_down_before_the_lease_is_a_station_diagnosis(
    project, home, local_lab, tmp_path, short_lost
):
    with loopback_agent(local_lab, tmp_path / "lb", faults=True) as lb:
        assert lb.net is not None
        lb.net.set("drop")
        rec, recs, _ = run_hw(project, home, lb.inventory, station="nrf-a")
    hw = next(r for r in recs if r.variant == "hw")
    assert hw.status == "broken"
    assert any(d.code == "agent_unreachable" and d.kind == "station" for d in hw.diagnoses), (
        hw.diagnoses
    )
    assert rec.outcome == "incomplete"


def test_slow_network_still_passes(project, home, local_lab, tmp_path, short_lost):
    with loopback_agent(local_lab, tmp_path / "lb", faults=True) as lb:
        assert lb.net is not None
        lb.net.set("delay", delay_s=0.05)  # 50 ms each way per chunk
        rec, _, _ = run_hw(project, home, lb.inventory, station="nrf-a")
    assert rec.outcome == "passed", [(j.key, j.status, j.reason) for j in rec.jobs]


def test_coordinator_gone_agent_tears_down(local_lab, tmp_path, short_lost):
    with loopback_agent(local_lab, tmp_path / "lb", lost_s=LOST, faults=True) as lb:
        assert lb.net is not None
        h = open_station(lb.inventory.get("fake-bench/nrf-a"))
        h.dut.power.on()
        assert FakeBoard("nrf-a").read()["powered"] is True
        lb.net.set("blackhole")
        deadline = time.monotonic() + LOST * 4
        # the lease is dropped first, then torn down: wait for the power-off itself
        while (
            lb.agent.leases or FakeBoard("nrf-a").read()["powered"]
        ) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not lb.agent.leases
        assert FakeBoard("nrf-a").read()["powered"] is False
        with pytest.raises(DriverError) as e:
            h.dut.power.on()
        assert e.value.code == "agent_unreachable"
        h.close()


# ------------------------------------------------------------------------ the coordinator (daemon)
def _registration(lb, inv: Inventory) -> dict:
    return {
        "name": lb.agent.name,
        "url": lb.url,
        "key": lb.agent.key,
        "protocol": protocol.PROTOCOL_VERSION,
        "stations": [station_json(s) for s in inv.stations],
    }


def test_daemon_runs_jobs_on_a_registered_agent(project, home, local_lab, tmp_path):
    from hillab.sched.client import DaemonClient

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, no_idle_canary(), None, poll=False)
        d.start()
        try:
            r = d.register_agent(_registration(lb, local_lab))
            assert sorted(r["stations"]) == ["fake-bench/nrf-a", "fake-bench/nrf-b"]
            assert (
                home.root / "agents" / "bench1--fake-bench.yaml"
            ).stat().st_mode & 0o777 == 0o600
            client = DaemonClient(home)
            run = client.submit_and_follow(
                RunRequest(plan_root=project, filters=Filters(kinds=["hardware"])),
                lambda k, d: None,
            )
            assert run["outcome"] == "passed", run
            st = client.get("/status")
            assert st["agents"]["bench1"]["link"] == "ok"
            assert st["stations"]["fake-bench/nrf-a"]["state"] == "ready"
        finally:
            d.stop()


def test_lost_agent_makes_stations_suspect_until_it_returns(home, local_lab, tmp_path, short_lost):
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, no_idle_canary(), None, poll=False)
        d.start()
        try:
            body = _registration(lb, local_lab)
            d.register_agent(body)
            assert d.stations is not None
            deadline = time.monotonic() + LOST * 3
            while d.stations.state("fake-bench/nrf-a") != "suspect" and time.monotonic() < deadline:
                time.sleep(0.1)
            assert d.stations.state("fake-bench/nrf-a") == "suspect"
            time.sleep(1.0)  # no canary while it's lost: it would quarantine a healthy board
            assert d.stations.state("fake-bench/nrf-a") == "suspect"
            d.register_agent(body)  # back: the health loop's canary runs through the agent
            deadline = time.monotonic() + 20
            while d.stations.state("fake-bench/nrf-a") != "ready" and time.monotonic() < deadline:
                time.sleep(0.1)
            assert d.stations.state("fake-bench/nrf-a") == "ready"
        finally:
            d.stop()


def test_an_agent_on_another_release_is_told_not_refused(home, local_lab, tmp_path, caplog):
    from typer.testing import CliRunner

    from hillab import __version__
    from hillab.cli import app

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, no_idle_canary(), None, poll=False)
        d.start()
        try:
            body = _registration(lb, local_lab)
            for _ in range(3):
                d.register_agent({**body, "version": "0.0.1"})
            said = [r for r in caplog.records if "runs hillab 0.0.1" in r.getMessage()]
            assert len(said) == 1  # not with every heartbeat
            assert d.agent_json("bench1", d.agents["bench1"])["other_release"] is True
            out = CliRunner().invoke(app, ["status", "--home", str(home.root)]).output
            assert "hillab 0.0.1 (not the coordinator's release)" in out, out
            d.register_agent({**body, "version": __version__})  # upgraded
            assert "other_release" not in d.agent_json("bench1", d.agents["bench1"])
            out = CliRunner().invoke(app, ["status", "--home", str(home.root)]).output
            assert f"hillab {__version__}" in out and "not the coordinator's" not in out
        finally:
            d.stop()


def _until(what, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not what() and time.monotonic() < deadline:
        time.sleep(0.05)
    return bool(what())


def _restarted(home, lb, inv) -> tuple[Daemon, dict]:
    """A coordinator started again, that knows an agent which hasn't come back yet."""
    body = _registration(lb, inv)
    before = Daemon(home, no_idle_canary(), None, poll=False)
    before.start()
    before.register_agent(body)
    before.stop()
    d = Daemon(home, no_idle_canary(), None, poll=False)
    d.start()
    return d, body


def test_after_a_restart_an_agent_has_longer_to_reconnect(home, local_lab, tmp_path, short_lost):
    sid = "fake-bench/nrf-a"
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d, body = _restarted(home, lb, local_lab)
        try:
            assert d.stations is not None and d.agents["bench1"].link() == "reconnecting"
            # no job gets its station meanwhile: it waits, as for a station in use elsewhere
            assert not d.stations.acquire(sid, "job-1")
            assert d.stations.info[sid].detail == "waiting for its agent to reconnect"
            time.sleep(LOST * 1.5)  # past the ordinary limit
            assert d.agents["bench1"].link() == "reconnecting"
            assert d.stations.state(sid) == "ready"
            d.register_agent(body)
            assert d.agents["bench1"].link() == "ok"
            assert d.stations.acquire(sid, "job-1")
            d.stations.release(sid)
            kinds = [e["kind"] for e in d.state.station_events(sid)]
            assert not any("suspect" in k or k == "agent_back" for k in kinds), kinds
            # back once, it has the ordinary limit again
            assert _until(lambda: d.agents["bench1"].lost, LOST * 2.5)
        finally:
            d.stop()


def test_an_agent_that_never_comes_back_after_a_restart_is_lost(
    home, local_lab, tmp_path, short_lost
):
    sid = "fake-bench/nrf-a"
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d, _ = _restarted(home, lb, local_lab)
        try:
            assert d.stations is not None
            limit = LOST * protocol.RECONNECT_FACTOR
            assert _until(lambda: d.stations.state(sid) == "suspect", limit + 5)
            assert d.agents["bench1"].link() == "lost"
        finally:
            d.stop()


def test_agent_back_is_in_the_station_history_and_survives_a_rebuild(home, local_lab, tmp_path):
    """``agent_back`` (no state change) goes to ``history.jsonl`` too, not only the index."""
    import json

    from hillab.records.index import Index
    from hillab.sched.state import SchedState

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, no_idle_canary(), None, poll=False)
        d.start()
        try:
            body = _registration(lb, local_lab)
            d.register_agent(body)
            d.agents[body["name"]].lost = True  # as the watch marks it after LOST_S
            d.register_agent(body)
        finally:
            d.stop()
    sid = "fake-bench/nrf-a"
    lines = (home.results / "stations" / "fake-bench__nrf-a" / "history.jsonl").read_text()
    back = [e for e in map(json.loads, lines.splitlines()) if e["kind"] == "agent_back"]
    assert back and back[-1]["detail"] == f"agent {body['name']} reachable again"
    rebuilt = Index.rebuild(tmp_path / "rebuilt.db", home.results)
    assert "agent_back" in {e["kind"] for e in SchedState(rebuilt).station_events(sid)}


def test_registration_refuses_clashes_and_old_protocols(home, local_lab, tmp_path):
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, no_idle_canary(), local_lab, poll=False)
        try:
            with pytest.raises(ValueError, match="already served by this host"):
                d.register_agent(_registration(lb, local_lab))
            body = {**_registration(lb, local_lab), "protocol": 99}
            with pytest.raises(ValueError, match="protocol"):
                d.register_agent(body)
        finally:
            pass


@pytest.mark.parametrize(
    ("path", "status"),
    [("/stations/fake-bench~nrf-a/teardown", 200), ("/leases/none/heartbeat", 410)],
)
def test_the_agent_answers_once_it_has_the_whole_request(local_lab, tmp_path, path, status):
    """These routes don't use the request's body. Answering before it arrived closed the
    connection under it, and on Windows the answer could be lost (#221)."""
    import socket

    with loopback_agent(local_lab, tmp_path / "lb", tunnel=False) as lb:
        ref = lb.inventory.stations[0].agent
        assert ref is not None
        with socket.create_connection(("127.0.0.1", int(ref.url.rsplit(":", 1)[1]))) as s:
            s.sendall(
                f"POST {path} HTTP/1.1\r\nHost: agent\r\nConnection: close\r\n"
                f"Authorization: Bearer {ref.resolved_key()}\r\nContent-Length: 2\r\n\r\n".encode()
            )
            s.settimeout(1)
            with pytest.raises(TimeoutError):
                s.recv(1)
            s.sendall(b"{}")
            s.settimeout(10)
            assert s.recv(100).startswith(f"HTTP/1.1 {status} ".encode())


def test_agent_api_needs_its_key(local_lab, tmp_path):
    import json
    import urllib.error
    import urllib.request

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        for headers in ({}, {"Authorization": "Bearer nope"}):
            req = urllib.request.Request(
                lb.url + "/leases",
                data=json.dumps({"station": "fake-bench/nrf-a"}).encode(),
                headers={"Content-Type": "application/json", **headers},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=5)
            assert e.value.code == 401
        assert not lb.agent.leases


def test_a_lease_ending_while_the_agent_is_lost_leaves_the_station_suspect(
    home, local_lab, tmp_path, short_lost
):
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, no_idle_canary(), None, poll=False)
        d.start()
        try:
            body = _registration(lb, local_lab)
            d.register_agent(body)
            lease = d.lease_start("fake-bench/nrf-a", by="alice", seconds=300)
            deadline = time.monotonic() + LOST * 3
            while not d.agents["bench1"].lost and time.monotonic() < deadline:
                time.sleep(0.1)
            assert d.agents["bench1"].lost
            d.lease_end(lease["lease_id"])
            assert d.stations is not None
            assert d.stations.state("fake-bench/nrf-a") == "suspect"
        finally:
            d.stop()


def test_a_station_busy_on_the_agent_host_is_not_scheduled(project, home, local_lab, tmp_path):
    from hillab.sched.client import DaemonClient
    from hillab.station.lock import StationLock

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        # something on the bench host itself (its own daemon, `lab lease`) holds nrf-a
        held = StationLock(lb.agent.locks, "fake-bench/nrf-a").acquire()
        d = Daemon(home, no_idle_canary(), None, poll=False)
        d.start()
        try:
            body = {**_registration(lb, local_lab), "busy": lb.agent.busy()}
            assert body["busy"] == ["fake-bench/nrf-a"]
            d.register_agent(body)
            run = DaemonClient(home).submit_and_follow(
                RunRequest(plan_root=project, filters=Filters(kinds=["hardware"])),
                lambda k, d: None,
            )
            assert run["outcome"] == "passed", run
            hw = next(j for j in run["jobs"] if j["key"].startswith("test:smoke:hw"))
            assert hw["station_id"] == "fake-bench/nrf-b" and hw["attempts"] == 1
            assert d.stations is not None and d.stations.state("fake-bench/nrf-a") == "ready"
        finally:
            d.stop()
            held.release()


def assert_spaced(got: list[tuple[float, str]], dues: list[float]) -> None:
    """Lines printed 100 ms apart on the agent are scheduled exactly 100 ms apart (what broken
    playout gets wrong, by 50 ms and more), and none is delivered before its time. How late the
    playout thread wakes is up to the runner, so delivery times are only checked loosely."""
    gaps = [b - a for a, b in itertools.pairwise(dues)]
    assert all(abs(g - 0.1) < 0.001 for g in gaps), gaps
    late = [at - due for (at, _), due in zip(got, dues, strict=True)]
    assert all(-0.001 < x < 0.2 for x in late), late


def test_console_playout_removes_network_jitter():
    from hillab.remote.client import Playout

    got: list[tuple[float, str]] = []
    dues: list[float] = []

    def deliver(k, d):
        got.append((time.monotonic(), d))
        dues.append(po.delivering or 0.0)

    po = Playout(deliver, delay=0.25)
    t0 = time.monotonic()
    # the board printed a line at agent times 0.0, 0.1, 0.2, 0.3; the network delivered them
    # with 0-150 ms of jitter (the second one late, the third early)
    for at, arrive in ((0.0, 0.05), (0.1, 0.30), (0.2, 0.31), (0.3, 0.36)):
        while time.monotonic() - t0 < arrive:
            time.sleep(0.002)
        po.push("data", f"line {at}", at=t0 - 0.05 + at)
    time.sleep(0.5)
    po.close()
    assert [d for _, d in got] == ["line 0.0", "line 0.1", "line 0.2", "line 0.3"]
    assert_spaced(got, dues)


def test_mark_flushes_buffered_output():
    from hillab.remote.client import Playout

    got: list[str] = []
    po = Playout(lambda k, d: got.append(d), delay=5.0)
    po.push("data", "old banner", at=time.monotonic())
    po.flush()  # what RemoteConsole.mark() does before ignoring "output so far"
    assert got == ["old banner"]
    po.close()


def _remote_console():
    """A RemoteConsole, and a function that feeds it messages as if from the agent, offline."""
    import json
    from types import SimpleNamespace

    from hillab.remote.client import RemoteConsole
    from hillab.station.drivers.base import ActionLog

    lease = SimpleNamespace(
        client=SimpleNamespace(ref=SimpleNamespace(name="a")),
        on_lost=[],
        lost=None,
        clock="a",
        host="agent a",
        link_trouble=lambda start: None,
    )
    con = RemoteConsole(lease, "dut", None, ActionLog())  # type: ignore[arg-type]
    con._opened = True
    con._ws = SimpleNamespace(send=lambda data: None)

    def stream(items):
        con._ws = [json.dumps(m) for m in items]
        con._closed = True  # the list ends; that isn't the agent going away
        con._read()
        con._closed = False
        con._ws = SimpleNamespace(send=lambda data: None)
        con._playout.flush()

    return con, stream


def test_a_console_says_what_the_agent_opened_and_passes_on_its_notes():
    con, stream = _remote_console()
    notes = []
    con.watch_notes(lambda text, standing: notes.append((text, standing)))
    stream(
        [
            {"t": "about", "d": "serial /dev/ttyACM0 at 115200 baud"},
            {"t": "note", "d": "no block", "standing": True},
            {"t": "data", "d": "hello\n", "at": 1.0},
        ]
    )
    assert con.describe() == "serial /dev/ttyACM0 at 115200 baud"
    assert notes == [("no block", True)] and con.output == "hello\n"

    # an agent of an earlier release only sends output: the driver's name, without a wait
    old, stream = _remote_console()
    old._driver = "serial"
    stream([{"t": "data", "d": "hello\n", "at": 1.0}])
    assert old.describe() == "serial"


def test_a_late_banner_does_not_hide_a_board_that_went_silent_after_the_command():
    # CI (remote mode): the boot banner left the board before the test's command but reached
    # the coordinator after it, so a hung firmware read as "answered something, then timed out"
    # (expect_timeout, a code failure at once) instead of silence (retried, then hang_confirmed).
    from hillab.station.drivers.base import ExpectTimeout

    con, stream = _remote_console()
    con.send("ping\n")
    stream([{"t": "sent", "at": 2.0}, {"t": "data", "d": "*** Booting Zephyr\n", "at": 1.0}])
    with pytest.raises(ExpectTimeout) as e:
        con.expect("pong", timeout=0.2)
    assert e.value.silent

    # an answer after the command, however wrong, isn't silence
    con.send("ping\n")
    stream([{"t": "sent", "at": 3.0}, {"t": "data", "d": "error: unknown command\n", "at": 3.1}])
    with pytest.raises(ExpectTimeout) as e:
        con.expect("pong", timeout=0.2)
    assert not e.value.silent


def test_console_playout_keeps_spacing_when_latency_drops():
    # Tailscale: the first chunks are slow, later ones fast. Re-estimating the clock offset
    # from the fastest chunk mid-stream bunched the ticks together (478 ms for 500 ms).
    from hillab.remote.client import Playout

    got: list[tuple[float, str]] = []
    dues: list[float] = []

    def deliver(k, d):
        got.append((time.monotonic(), d))
        dues.append(po.delivering or 0.0)

    po = Playout(deliver, delay=0.25)
    t0 = time.monotonic()
    for i, latency in enumerate((0.20, 0.15, 0.10, 0.05, 0.0, 0.0)):
        at = i * 0.1
        while time.monotonic() - t0 < at + latency:
            time.sleep(0.002)
        po.push("data", f"tick {i}", at=t0 + at)
    time.sleep(0.7)
    po.close()
    assert len(got) == 6
    assert_spaced(got, dues)


def test_a_station_being_torn_down_is_not_reported_busy(local_lab, tmp_path, monkeypatch):
    # The agent drops a lease, tears it down, then frees the lock: a heartbeat in between
    # mustn't tell the coordinator something else on the host holds the board.
    import hillab.sched.executor as executor

    seen: list[list[str]] = []
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        real = executor.station_teardown

        def slow_teardown(station, attachments):
            seen.append(lb.agent.busy())  # what a heartbeat would send right now
            return real(station, attachments)

        monkeypatch.setattr(executor, "station_teardown", slow_teardown)
        h = open_station(lb.inventory.get("fake-bench/nrf-a"))
        h.close()
    assert seen and seen[0] == []


def test_an_edited_station_on_the_agent_reaches_the_coordinator(home, local_lab, tmp_path):
    # Same stations, new settings (a hub label, a board label): the daemon must not keep its
    # old copy, or it schedules on labels the bench no longer has.
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, no_idle_canary(), None, poll=False)
        d.start()
        try:
            body = _registration(lb, local_lab)
            d.register_agent(body)
            assert d.inventory is not None
            st = next(s for s in body["stations"] if s["id"] == "nrf-a")
            st["labels"] = {**(st.get("labels") or {}), "rev": "b"}
            d.register_agent(body)
            assert d.inventory.get("fake-bench/nrf-a").labels.get("rev") == "b"
            assert '"rev": "b"' in (home.root / "agents" / "bench1--fake-bench.yaml").read_text()
        finally:
            d.stop()


def test_console_response_time_through_an_agent_is_the_boards(local_lab, tmp_path):
    """matched_at - sent_at measures the board, not the playout delay or the network: the
    timing test's ping round trip read ~290 ms through the Pi's agent, all of it playout."""
    from hillab.station.drivers.fake import FakeBoard

    FakeBoard("nrf-a").update(responses={"ping": "pong"})
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        h = open_station(lb.inventory.get("fake-bench/nrf-a"))
        try:
            con = h.dut.console
            for _ in range(3):
                t0 = time.monotonic()
                con.send(b"ping\r\n")
                con.expect("pong", timeout=5)
                wall = time.monotonic() - t0
                assert con.sent_at is not None and con.matched_at is not None
                board = con.matched_at - con.sent_at
                assert wall > 0.2  # the playout's 0.25 s, at least
                # without the 0.25 s playout (wall has it); relative to wall, as a stalled CI
                # runner stretches both
                assert 0 <= board < wall - 0.2, (board, wall)
        finally:
            h.close()


def test_agents_send_their_host_profile(home, local_lab, tmp_path, monkeypatch):
    """Decision 0009, step 3: the coordinator keeps each agent's host profile (for status and
    for check) and writes it down only when it changes."""
    from hillab import placement
    from hillab.remote.registry import read_profiles

    pi = {"os": "linux", "arch": "aarch64", "emulates": [], "access": ["usb"], "tools": {}}
    monkeypatch.setattr(placement, "probe_profile", lambda tools=(): dict(pi))
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        assert lb.agent.info()["profile"]["arch"] == "aarch64"
        d = Daemon(home, no_idle_canary(), None, poll=False)
        try:
            from fastapi.testclient import TestClient

            from hillab.api.app import create_app

            api = TestClient(create_app(d, tcp=False))  # through the API, as an agent does
            body = {**_registration(lb, local_lab), "profile": lb.agent.profile()}
            assert api.post("/agents/register", json=body).status_code == 200
            assert d.agents["bench1"].to_json()["profile"]["arch"] == "aarch64"
            sent = {**pi, "drivers": lb.agent.profile()["drivers"]}  # decision 0021
            assert {"power.fake", "flash.west", "meter.ppk2"} <= set(sent["drivers"])
            assert read_profiles(home.root / "agents") == {"bench1": sent}
            d.register_agent(_registration(lb, local_lab))  # an older agent: kept as it was
            assert d.agents["bench1"].profile == sent
        finally:
            d.stop()


def test_instruments_and_slots_go_through_the_generic_call(local_lab, tmp_path):
    """Decision 0021: an instrument the coordinator has no class for, called on the agent."""
    from hillab.station.inventory import Instrument

    st = local_lab.get("fake-bench/nrf-a")
    st.instruments.append(
        Instrument.model_validate(
            {
                "id": "temp",
                "kind": "instrument",
                "driver": "tests.helpers.instruments:Thermometer",
                "celsius": 30,
            }
        )
    )
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        h = open_station(lb.inventory.get("fake-bench/nrf-a"))
        try:
            temp = h.dut.instruments["temp"]
            assert temp.read() == 30.0
            temp.set_offset(-2.5)
            assert temp.read() == 27.5
            with pytest.raises(DriverError) as e:  # not in its `remote`: refused there
                temp.unplug()
            assert "no remote operation 'unplug'" in str(e.value)
            with pytest.raises(AttributeError):  # not a power method: refused here
                h.dut.power.format_disk()
            h.dut.power.cycle()  # a slot's method through the same call
            assert "agent:fake.cycle ok" in "\n".join(a.line() for a in h.actions.entries)
        finally:
            h.close()


def test_a_station_whose_agent_lacks_its_driver_is_not_leased(project, home, local_lab, tmp_path):
    """Decision 0021: the agent's profile says which drivers it has. A station naming one it
    lacks gets no job: the job is unschedulable (the lab's fault), naming the driver, instead
    of failing on the agent as the test's."""
    from hillab.sched.client import DaemonClient

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, no_idle_canary(), None, poll=False)
        d.start()
        try:
            profile = lb.agent.profile()
            lacking = {**profile, "drivers": [x for x in profile["drivers"] if x != "power.fake"]}
            d.register_agent({**_registration(lb, local_lab), "profile": lacking})
            run = DaemonClient(home).submit_and_follow(
                RunRequest(plan_root=project, filters=Filters(kinds=["hardware"])),
                lambda k, d: None,
            )
            assert run["outcome"] != "failed", run  # not the test's fault
            rec = next(
                r
                for p in ResultsTree(home.results).records(run["run_id"])
                if (r := ResultsTree(home.results).read_record(p)).status == "broken"
            )
            (diag,) = [x for x in rec.diagnoses if x.code == "unschedulable"]
            assert "agent bench1 has no power.fake driver installed" in diag.message
            # what `lab show` and `lab check` say of it on the coordinator
            from hillab.remote.registry import read_profiles
            from hillab.station.drivers import missing_on_agent

            assert d.inventory is not None
            st = d.inventory.get("fake-bench/nrf-a")
            assert missing_on_agent(st, read_profiles(home.root / "agents")) == ["power.fake"]
            assert missing_on_agent(st, {}) == []  # no profile yet: not held against it
        finally:
            d.stop()


def test_a_canary_ends_a_lease_whose_heartbeats_stopped(local_lab, tmp_path, short_lost):
    """Bench, Dec 16 2026 (decision 0024's link drill): after a frozen agent resumed, the
    coordinator's canary arrived before the agent's expiry loop and found the station held by
    the dead job's lease; the canary failed and the board was quarantined. The canary ends
    such a lease first."""
    FakeBoard("nrf-a").update(banners={"canaries/": "canary ok"})
    with loopback_agent(local_lab, tmp_path / "lb", lost_s=LOST) as lb:
        h = open_station(lb.inventory.get("fake-bench/nrf-a"))
        (lid,) = lb.agent.leases
        lb.agent.leases[lid].beat -= LOST * 10  # its heartbeats stopped long ago
        res = lb.agent.canary("fake-bench/nrf-a")
        assert res["ok"], res
        assert not lb.agent.leases
        with contextlib.suppress(DriverError):
            h.close()


def test_dut_shell_runs_on_the_agent(local_lab, tmp_path, monkeypatch):
    """Decision 0025: the agent has the board's link, so the shell's calls run there; files
    go up as artifacts and come back as bytes; a driver error keeps its code."""
    from hillab.station.handle import Node
    from hillab.station.linux import Result

    calls = []

    class AgentSideShell:  # what Node.shell is on the agent's host
        via = "ssh"

        def run(self, command, timeout):
            calls.append(("run", command, timeout))
            if command == "down":
                raise DriverError("ssh 169.254.7.2: No route to host", code="ssh_unreachable")
            return Result(3 if command == "false" else 0, f"ran {command}\n")

        def put(self, local, remote, timeout):
            calls.append(("put", local.read_bytes(), remote))

        def get(self, remote, timeout):
            calls.append(("get", remote))
            return b"\x00log"

    shell = AgentSideShell()
    monkeypatch.setattr(Node, "shell", property(lambda self: shell))
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        h = open_station(lb.inventory.get("fake-bench/nrf-a"))
        try:
            rc, out = h.dut.shell.run("uname -r", timeout="7s")
            assert (rc, out) == (0, "ran uname -r\n") and h.dut.shell.via == "ssh"
            assert h.dut.shell.run("false").rc == 3
            with pytest.raises(DriverError) as e:
                h.dut.shell.run_ok("false")
            assert e.value.code == "command_failed"
            (tmp_path / "fixture.bin").write_bytes(b"\x01\x02")
            h.dut.shell.put(tmp_path / "fixture.bin", "/tmp/fixture.bin")
            assert h.dut.shell.get("/var/log/app.log") == b"\x00log"
            with pytest.raises(DriverError) as e:
                h.dut.shell.run("down")
            assert e.value.code == "ssh_unreachable"
        finally:
            h.close()
    assert calls[0] == ("run", "uname -r", 7.0)
    assert ("put", b"\x01\x02", "/tmp/fixture.bin") in calls
    assert ("get", "/var/log/app.log") in calls
