"""Operator commands (M4): drain, interactive leases, canary reflash after jobs, repro."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hillab.cli import app as cli
from hillab.home import Config, HealthConfig
from hillab.plan.compile import Filters
from hillab.records.index import Index
from hillab.records.models import TestRecord
from hillab.records.writer import ResultsTree
from hillab.sched.client import DaemonClient
from hillab.sched.daemon import Daemon
from hillab.sched.engine import Engine, RunRequest
from hillab.sched.state import SchedState
from hillab.sched.stations import StationBook
from hillab.station.drivers.fake import FakeBoard
from hillab.station.inventory import Inventory
from tests.helpers.project import REPO

LAB = REPO / "tests" / "fixtures" / "fake_lab"
CANARY = "canaries/nrf52840dk.hex"
GIT = ["-c", "user.email=t@example.com", "-c", "user.name=t"]


def image(board: str) -> str:
    return FakeBoard(board).read().get("image", "")


def flashes(board: str) -> int:
    return sum(1 for a in FakeBoard(board).read().get("log", []) if a.startswith("flash"))


def invoke(home, *args: str):
    return CliRunner().invoke(cli, [*args, "--home", str(home.root)])


# ------------------------------------------------------------------ drain
def test_drain_waits_for_a_busy_station(tmp_path: Path, fake_lab):
    book = StationBook(fake_lab, tmp_path / "locks", None)
    sid = "fake-bench/nrf-a"
    assert book.acquire(sid, "job-1")
    assert book.state(sid) == "leased"
    assert book.drain(sid, "hub swap") == "leased"  # not now: a job holds it
    book.report_job(
        sid,
        TestRecord(test_id="t", job_id="job-1", run_id="r", status="passed", started_at="x"),
        True,
    )
    book.release(sid)
    assert book.state(sid) == "drained"
    assert book.undrain(sid, "back") == "ready"
    assert book.drain(sid, "idle") == "drained"  # a free station drains at once


def test_drained_station_gets_no_jobs_until_undrained(project, home, fake_lab):
    lab = ["--inventory", str(LAB)]
    r = invoke(home, "lab", "drain", "nrf-a", "-r", "rewiring", *lab)
    assert r.exit_code == 0, r.output
    assert "drained" in r.output
    engine = Engine(
        home,
        Config(health=HealthConfig(canary_idle=None)),
        inventory=fake_lab,
        index=Index(home.index_location),
    )
    record = engine.execute(
        engine.prepare(RunRequest(plan_root=project, filters=Filters(kinds=["hardware"])))
    )
    assert record.outcome == "passed"
    assert {j.station_id for j in record.jobs if j.kind == "test"} == {"fake-bench/nrf-b"}
    assert flashes("nrf-a") == 0
    r = invoke(home, "lab", "undrain", "nrf-a", *lab)
    assert r.exit_code == 0 and "ready" in r.output, r.output
    assert invoke(home, "lab", "undrain", "nrf-a", *lab).exit_code == 1  # not drained


# ------------------------------------------------------------------ canary reflash
def test_station_is_reflashed_with_its_canary_after_a_job(project, home, fake_lab):
    engine = Engine(home, Config(health=HealthConfig(canary_idle=None)), inventory=fake_lab)
    events: list[tuple[str, dict]] = []
    engine.listener = lambda k, d: events.append((k, d))
    record = engine.execute(
        engine.prepare(
            RunRequest(plan_root=project, filters=Filters(kinds=["hardware"]), station="nrf-a")
        )
    )
    assert record.outcome == "passed"
    assert image("nrf-a").endswith(CANARY)  # not the test's firmware
    assert ("canary", {"station": "fake-bench/nrf-a", "why": "teardown"}) in events

    off = Engine(
        home,
        Config(health=HealthConfig(canary_idle=None, reflash_after_job=False)),
        inventory=fake_lab,
    )
    rec = off.execute(
        off.prepare(
            RunRequest(plan_root=project, filters=Filters(kinds=["hardware"]), station="nrf-b")
        )
    )
    assert rec.outcome == "passed"
    assert not image("nrf-b").endswith(CANARY)


# ------------------------------------------------------------------ leases
@pytest.fixture
def daemon(home, fake_lab):
    d = Daemon(home, Config(health=HealthConfig(canary_idle=None)), fake_lab, poll=False)
    d.lease_sweep_s = 0.2
    d.start()
    yield d
    d.stop()


def test_lease_through_the_daemon_runs_code_then_reflashes(daemon, home, tmp_path: Path):
    out = tmp_path / "seen.txt"
    code = (
        "dut.power.cycle(); flash('" + str(LAB / CANARY) + "'); "
        f"dut.console.expect('canary ok', timeout=5); open({str(out)!r}, 'w').write(station.id)"
    )
    r = invoke(
        home, "lab", "lease", "board=nrf52840dk", "--for", "5m", "-c", code, "--inventory", str(LAB)
    )
    assert r.exit_code == 0, r.output
    sid = out.read_text()
    assert f"{sid}: lease ended, now ready" in r.output
    status = DaemonClient(home).get("/status")
    assert status["stations"][sid]["state"] == "ready" and status["leases"] == []


def test_status_shows_a_drain_that_waits_for_a_busy_station(daemon, home):
    sid = "fake-bench/nrf-b"
    lease = daemon.lease_start("nrf-b", by="me", seconds=300)
    assert "drain_pending" not in daemon.status()["stations"][sid]
    assert daemon.drain("nrf-b", by="ann", reason="broken cable")["pending"]
    st = DaemonClient(home).get("/status")["stations"][sid]
    assert st["state"] == "leased" and st["drain_pending"] == "drained by ann: broken cable"
    line = next(ln for ln in invoke(home, "status").output.splitlines() if sid in ln)
    assert "drain pending: drained by ann: broken cable" in line
    daemon.lease_end(lease["lease_id"])
    st = daemon.status()["stations"][sid]
    assert st["state"] == "drained" and "drain_pending" not in st


def test_a_pending_drain_survives_a_restart(home, fake_lab):
    """A coordinator killed while a drain waited for a job (#291)."""
    sid, cfg = "fake-bench/nrf-b", Config(health=HealthConfig(canary_idle=None))
    state = SchedState(Index(home.index_location))
    book = StationBook(fake_lab, home.locks, None, persist=state.save_station)
    assert book.acquire(sid, "job-1")
    assert book.drain(sid, "drained by ann: broken cable") == "leased"
    book.info[sid].lock.release()  # as the kernel does when the process dies
    state.index.engine.dispose()
    for _ in range(2):  # and it stays so over the next one
        d = Daemon(home, cfg, fake_lab, poll=False)
        d.start()
        try:
            st = d.status()["stations"][sid]
            assert st["state"] == "drained" and st["drains"] == ["drained by ann: broken cable"]
            assert d.status()["stations"]["fake-bench/nrf-a"]["state"] == "ready"
        finally:
            d.stop()


def test_requalify_for_one_reason_leaves_others_drains(daemon, home):
    """Somebody drains a station that maintain.yml has already drained (#297)."""
    lab = ("--inventory", str(LAB))
    sid = "fake-bench/nrf-b"
    mine = ("lab", "requalify", "nrf-b", "--drained-for", "updating pi", *lab)
    daemon.drain("nrf-b", by="ansible", reason="updating pi")
    daemon.drain("nrf-b", by="ann", reason="broken cable")
    line = next(ln for ln in invoke(home, "status").output.splitlines() if sid in ln)
    assert "drained by ansible: updating pi; drained by ann: broken cable" in line
    flashed = flashes("nrf-b")
    r = invoke(home, *mine)
    assert r.exit_code == 0 and "still drained: drained by ann: broken cable" in r.output
    assert flashes("nrf-b") == flashed  # ann may be at the board: no canary
    assert daemon.status()["stations"][sid]["drains"] == ["drained by ann: broken cable"]
    assert invoke(home, *mine).exit_code == 0 and daemon.stations.state(sid) == "drained"
    # by hand, without a reason, it ends whatever there is
    r = invoke(home, "lab", "requalify", "nrf-b", *lab)
    assert r.exit_code == 0 and daemon.stations.state(sid) == "ready", r.output
    daemon.drain("nrf-b", by="ansible", reason="updating pi")
    assert invoke(home, *mine).exit_code == 0 and daemon.stations.state(sid) == "ready"


def test_a_drain_during_a_requalify_keeps_the_station_out(daemon, monkeypatch):
    sid = "fake-bench/nrf-b"
    daemon.drain("nrf-b", by="ansible", reason="updating pi")
    canary = daemon.health._canary

    def drained_meanwhile(s, why):
        daemon.drain("nrf-b", by="ann", reason="broken cable")
        return canary(s, why)

    monkeypatch.setattr(daemon.health, "_canary", drained_meanwhile)
    daemon.requalify("nrf-b", drained_for="updating pi")
    st = daemon.status()["stations"][sid]
    assert st["state"] == "drained" and st["drains"] == ["drained by ann: broken cable"]


def test_a_lease_without_heartbeats_is_revoked_and_returned(daemon, home):
    res = daemon.lease_start("nrf-b", by="me", seconds=0.5)
    assert daemon.stations.state("fake-bench/nrf-b") == "leased"
    t0 = time.monotonic()
    while daemon.stations.state("fake-bench/nrf-b") != "ready":
        assert time.monotonic() - t0 < 30, daemon.stations.state("fake-bench/nrf-b")
        time.sleep(0.2)
    assert not daemon.lease_heartbeat(res["lease_id"])
    assert image("nrf-b").endswith(CANARY)


def test_lease_offline_refuses_a_locking_image_and_still_returns_the_station(
    home, tmp_path, fake_lab
):
    bad = tmp_path / "lock.hex"
    # nRF52 UICR APPROTECT = 0x00000000 (enabled)
    bad.write_text(":020000041000EA\n:0412080000000000E2\n:00000001FF\n")
    r = invoke(home, "lab", "lease", "nrf-a", "-c", f"flash({str(bad)!r})", "--inventory", str(LAB))
    assert r.exit_code == 1, r.output
    assert "GuardrailRefused" in r.output and "lease ended, now ready" in r.output
    assert flashes("nrf-a") == 1  # only the canary reflash at the end


# ------------------------------------------------------------------ repro
def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *GIT, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_repro_reruns_the_job_on_its_station_and_compares(project, home, fake_lab):
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "one")
    sha = git(project, "rev-parse", "HEAD")
    engine = Engine(
        home,
        Config(health=HealthConfig(canary_idle=None)),
        inventory=fake_lab,
        index=Index(home.index_location),
    )
    original = engine.execute(
        engine.prepare(
            RunRequest(
                plan_root=project,
                filters=Filters(kinds=["hardware"]),
                station="nrf-b",
                repo=str(project),
                commit=sha,
            )
        )
    )
    [job] = [j for j in original.jobs if j.kind == "test"]
    (project / "CHANGE").write_text("later work")  # the checkout must not see this
    git(project, "add", "-A")
    git(project, "commit", "-qm", "two")

    r = invoke(home, "repro", job.job_id, "--inventory", str(LAB))
    assert r.exit_code == 0, r.output
    assert "reproduced" in r.output and "same toolchain" in r.output
    runs = sorted(p.name for p in (home.results / "runs").iterdir())
    rerun = ResultsTree(home.results).read_run(runs[-1])
    assert rerun.commit == sha and rerun.requested_by and "repro of" in rerun.requested_by
    [rj] = [j for j in rerun.jobs if j.kind == "test"]
    assert rj.station_id == "fake-bench/nrf-b"

    assert invoke(home, "repro", "job_nope").exit_code == 2


def test_repro_through_the_daemon(project, home, fake_lab):
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "one")
    sha = git(project, "rev-parse", "HEAD")
    cfg = Config(health=HealthConfig(canary_idle=None))
    engine = Engine(home, cfg, inventory=fake_lab, index=Index(home.index_location))
    original = engine.execute(
        engine.prepare(
            RunRequest(
                plan_root=project,
                filters=Filters(tests=["unit"]),
                repo=str(project),
                commit=sha,
            )
        )
    )
    [job] = [j for j in original.jobs if j.kind == "test"]
    d = Daemon(home, cfg, fake_lab, poll=False)
    d.start()
    try:
        r = invoke(home, "repro", job.job_id, "--json")
        assert r.exit_code == 0, r.output
        assert '"reproduced": true' in r.output
    finally:
        d.stop()


ESP = "esp32c6_devkitc/esp32c6/hpcore"


@pytest.mark.parametrize("through", ["offline", "daemon"])
def test_repro_reruns_only_the_jobs_own_target(project, home, tmp_path: Path, through):
    """A test that runs on two boards: each job's repro is of that board alone (#278)."""
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text()
        .replace("targets: [nrf52840dk/nrf52840,", f"targets: [nrf52840dk/nrf52840, {ESP},")
        .replace("requires: { board: nrf52840dk }", "requires: { bench: both }")
    )
    lab = tmp_path / "two-boards.yaml"
    lab.write_text(
        "lab: two\nstations:\n"
        + "".join(
            f"  - id: {name}\n    labels: {{ bench: both }}\n    devices:\n"
            f"      - target: {target}\n"
            + "".join(
                f"        {slot}: {{ driver: fake, board: {name} }}\n"
                for slot in ("flash", "console", "power")
            )
            for name, target in (("nrf-a", "nrf52840dk/nrf52840"), ("esp-a", ESP))
        )
    )
    FakeBoard("esp-a").reset()
    FakeBoard("esp-a").update(boot_lines=["app ready"], responses={"ping": "pong"})
    inv = Inventory.load(lab)
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "one")
    cfg = Config(health=HealthConfig(canary_idle=None))
    engine = Engine(home, cfg, inventory=inv, index=Index(home.index_location))
    original = engine.execute(
        engine.prepare(
            RunRequest(
                plan_root=project,
                filters=Filters(kinds=["hardware"]),
                repo=str(project),
                commit=git(project, "rev-parse", "HEAD"),
            )
        )
    )
    tests = {j.target: j for j in original.jobs if j.kind == "test"}
    assert set(tests) == {"nrf52840dk/nrf52840", ESP}
    builds = {j.target: j for j in original.jobs if j.kind == "build"}
    d = Daemon(home, cfg, inv, poll=False) if through == "daemon" else None
    if d is not None:
        d.start()
    try:
        for job in (*tests.values(), builds[ESP]):
            r = invoke(home, "repro", job.job_id, "--json", "--inventory", str(lab))
            assert r.exit_code == 0, r.output
            out = next(
                json.loads(r.output[i:])
                for i in range(len(r.output))
                if r.output[i] == "{" and (i == 0 or r.output[i - 1] == "\n")
            )
            out = out.get("data", out)
            assert out["rerun_job"]["key"] == job.key
            rerun = ResultsTree(home.results).read_run(out["rerun"])
            assert rerun.outcome == "passed" and {j.target for j in rerun.jobs} == {job.target}
            assert len(rerun.jobs) == (1 if job.kind == "build" else 2)
    finally:
        if d is not None:
            d.stop()


# ------------------------------------------------------------------ the event stream (0023)
def test_the_event_stream_shows_a_drain_as_it_happens(daemon, home):
    import queue
    import threading

    got: queue.Queue = queue.Queue()

    def follow() -> None:
        try:
            for kind, data in DaemonClient(home).stream("/events", timeout=30):
                got.put((kind, data))
        except Exception as e:  # the daemon stopping at the end
            got.put(("closed", str(e)))

    threading.Thread(target=follow, daemon=True).start()
    kind, snap = got.get(timeout=10)
    assert kind == "snapshot"
    sid = sorted(snap["status"]["stations"])[0]
    assert snap["status"]["stations"][sid]["state"] == "ready"
    DaemonClient(home).post(f"/stations/{sid.replace('/', '~')}/drain", {"reason": "test"})
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        kind, data = got.get(timeout=10)
        if kind == "station" and data["id"] == sid:
            assert data["station"]["state"] == "drained"
            break
    else:
        raise AssertionError("no station event for the drain")


# ------------------------------------------------------------------ cancelling a run (0023)
def test_cancelling_a_running_run_stops_it_and_restores_the_board(
    daemon, home, project, monkeypatch
):
    from hillab.sched.client import DaemonError

    monkeypatch.setenv("FAKE_HANG", "1")  # the hardware test would sleep 60 s
    client = DaemonClient(home)
    rid = client.submit(
        {"plan_root": str(project), "filters": {"kinds": ["hardware"]}, "station": "nrf-a"}
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:  # until the hardware test is under way
        log = daemon.logs.get(rid)
        if log and any(e["kind"] == "job_started" and e["data"].get("station") for e in log.events):
            break
        time.sleep(0.1)
    time.sleep(2)
    t0 = time.monotonic()
    assert client.post(f"/runs/{rid}/cancel", {})["result"] == "stopping"
    run = client.follow(rid, None)
    assert time.monotonic() - t0 < 40
    assert run["outcome"] == "incomplete" and run["message"].startswith("cancelled by ")
    hw = next(j for j in run["jobs"] if j["kind"] == "test" and j.get("station_id"))
    assert hw["status"] == "skipped" and hw["reason"] == "cancelled"
    assert image("nrf-a").endswith(CANARY)  # its known-good image back, as after any job
    assert DaemonClient(home).get("/status")["stations"]["fake-bench/nrf-a"]["state"] == "ready"
    with pytest.raises(DaemonError, match="already finished"):
        client.post(f"/runs/{rid}/cancel", {})
    with pytest.raises(DaemonError):
        client.post("/runs/r_nosuchrun/cancel", {})


def test_cancelling_a_queued_run_takes_it_out_of_the_queue(daemon, home, project, monkeypatch):
    monkeypatch.setattr(daemon.state, "claim_next", lambda rank=None: None)  # nothing starts
    client = DaemonClient(home)
    rid = client.submit({"plan_root": str(project), "filters": {"kinds": ["hardware"]}})
    assert [q["run_id"] for q in client.get("/status")["queue"]] == [rid]
    assert client.post(f"/runs/{rid}/cancel", {})["result"] == "dequeued"
    assert client.get("/status")["queue"] == []
    run = client.get(f"/runs/{rid}")
    assert run["outcome"] == "incomplete" and "before it started" in run["message"]


# ------------------------------------------------------------------ forget
def gone_station(state, sid: str = "fake-bench/gone") -> str:
    """A station row left by a station its agent no longer offers."""
    from types import SimpleNamespace

    info = SimpleNamespace(
        state="ready",
        health=0.0,
        jobs_seen=3,
        last_used=None,
        last_canary=None,
        canary_failures=0,
        owner=None,
    )
    state.save_station(sid, info)
    return sid


def audit_kinds(home) -> list[str]:
    import json

    return [
        json.loads(line)["kind"]
        for f in sorted((home.root / "audit").glob("*.jsonl"))
        for line in f.read_text().splitlines()
    ]


@pytest.mark.plugin("audit")
def test_forget_drops_a_gone_stations_row_offline(home):
    from hillab.cli.common import read_index
    from hillab.sched.state import SchedState

    lab = ["--inventory", str(LAB)]
    home.ensure()
    state = SchedState(read_index(home))
    sid = gone_station(state)
    r = invoke(home, "lab", "forget", "fake-bench/nrf-a", *lab)
    assert r.exit_code == 1 and "in the inventory" in r.output, r.output
    r = invoke(home, "lab", "forget", sid, *lab)
    assert r.exit_code == 0 and "forgotten" in r.output, r.output
    assert sid not in SchedState(read_index(home)).station_states()
    assert "station.forgotten" in audit_kinds(home)
    r = invoke(home, "lab", "forget", sid, *lab)
    assert r.exit_code == 1 and "no station" in r.output, r.output


def test_forget_through_the_daemon(daemon, home):
    from hillab.sched.client import DaemonError

    sid = gone_station(daemon.state)
    client = DaemonClient(home)
    with pytest.raises(DaemonError, match="in the inventory"):
        client.post("/stations/fake-bench~nrf-a/forget", {"by": "ann"})
    assert client.post(f"/stations/{sid.replace('/', '~')}/forget", {"by": "ann"}) == {
        "station": sid,
        "forgotten": True,
    }
    assert sid not in daemon.state.station_states()
    with pytest.raises(DaemonError, match="no station"):
        client.post(f"/stations/{sid.replace('/', '~')}/forget", {"by": "ann"})
