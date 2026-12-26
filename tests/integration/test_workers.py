"""Decision 0015, sections 1 and 2: workers take test attempts and simulations from the daemon.

A worker is a loopback agent with no stations that takes ``tests`` and ``sims``. Lab tests on it
reach their stations through the daemon's station proxy (over TCP, with the attempt's token);
with ``execution.local: false`` the daemon runs nothing itself and a job no worker takes waits,
then is unschedulable.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from hillab.home import ApiConfig, Config, ExecutionConfig, HealthConfig
from hillab.plan.compile import Filters
from hillab.records.writer import ResultsTree
from hillab.remote import protocol
from hillab.remote.agent import station_json
from hillab.sched import job_attempts
from hillab.sched.daemon import Daemon
from hillab.sched.engine import RunRequest
from hillab.station.inventory import Inventory
from tests.conftest import FIXTURES
from tests.helpers.agent import loopback_agent
from tests.helpers.ports import free_port


@pytest.fixture
def local_lab(fake_lab):
    return Inventory.load(FIXTURES / "fake_lab")


def _register(d: Daemon, lb, stations: Inventory | None = None, runs: list[str] | None = None):
    d.register_agent(
        {
            "name": lb.agent.name,
            "url": lb.url,
            "key": lb.agent.key,
            "protocol": protocol.PROTOCOL_VERSION,
            "stations": [station_json(s) for s in (stations.stations if stations else [])],
            **({"runs": runs} if runs else {}),
        }
    )


def _records(home, run: dict) -> list:
    tree = ResultsTree(home.results)
    return [tree.read_record(p) for p in tree.records(run["run_id"])]


def _daemon(home, port: int, **execution) -> Daemon:
    cfg = Config(
        health=HealthConfig(canary_idle=None),
        api=ApiConfig(listen=f"127.0.0.1:{port}"),
        execution=ExecutionConfig(**execution),
    )
    return Daemon(home, cfg, None, poll=False)


@pytest.mark.plugin("workers")
def test_a_worker_runs_lab_tests_through_the_station_proxy(project, home, local_lab, tmp_path):
    from hillab.sched.client import DaemonClient

    port = free_port()
    d = _daemon(home, port)
    d.start()
    try:
        with (
            loopback_agent(local_lab, tmp_path / "bench", tunnel=False) as bench,
            loopback_agent(
                Inventory(),
                tmp_path / "w1",
                name="w1",
                tunnel=False,
                runs=["tests", "sims"],
                coordinator=f"http://127.0.0.1:{port}",
            ) as worker,
        ):
            _register(d, bench, local_lab)
            _register(d, worker, runs=["tests", "sims"])
            seen: list[tuple[str, dict]] = []
            run = DaemonClient(home).submit_and_follow(
                RunRequest(plan_root=project, filters=Filters(kinds=["hardware", "emulated"])),
                lambda k, data: seen.append((k, data)),
            )
            assert run["outcome"] == "passed", run
            tests = [r for r in _records(home, run) if r.kind == "test"]
            # each names the worker its code went to, for the lab view (decision 0026)
            on = [d for k, d in seen if k == "job_worker"]
            assert len(on) == len(tests) and {d["agent"] for d in on} == {"w1"}, seen
            assert {r.provider for r in tests} == {"lab", "qemu"}
            assert all(r.environment.get("worker") == "w1" for r in tests), [
                r.environment for r in tests
            ]
            # the attempts ran in the worker's home, the console came through the proxy
            assert worker.agent.jobs is not None and len(worker.agent.jobs.jobs) == len(tests)
            lab = next(r for r in tests if r.provider == "lab")
            assert any(a.endswith("console-dut.log") for a in lab.attachments), lab.attachments
            assert d.grants.active() == []
            st = DaemonClient(home).get("/status")
            assert all(s["state"] == "ready" for s in st["stations"].values()), st["stations"]
    finally:
        d.stop()


@pytest.mark.plugin("workers")
def test_a_long_attempt_on_a_worker_keeps_its_lease(
    project, home, local_lab, tmp_path, monkeypatch, caplog
):
    """A worker's attempt has its lease until it ends, however long that takes (it may build a
    runtime image first): the heartbeat goes on while it's there."""
    from hillab.sched.client import DaemonClient
    from hillab.sched.state import SchedState

    monkeypatch.setattr(job_attempts, "LEASE_BEAT_S", 0.1, raising=False)
    # well over a slow CI runner's stalls, which delay the heartbeats too
    timeout_s = 5.0
    revoke = SchedState.revoke_stale_leases
    monkeypatch.setattr(
        SchedState, "revoke_stale_leases", lambda self: revoke(self, timeout_s=timeout_s)
    )
    remote, held = job_attempts.on_worker, []

    def slow(eng, p, js, worker, spec, n, leased, *args):
        time.sleep(timeout_s + 1)
        if leased:
            held.append([x["station_id"] for x in eng.state.active_leases()])
        return remote(eng, p, js, worker, spec, n, leased, *args)

    monkeypatch.setattr(job_attempts, "on_worker", slow)
    port = free_port()
    d = _daemon(home, port)
    d.lease_sweep_s = 0.1
    d.start()
    try:
        with (
            loopback_agent(local_lab, tmp_path / "bench", tunnel=False) as bench,
            loopback_agent(
                Inventory(),
                tmp_path / "w1",
                name="w1",
                tunnel=False,
                runs=["tests"],
                coordinator=f"http://127.0.0.1:{port}",
            ) as worker,
        ):
            _register(d, bench, local_lab)
            _register(d, worker, runs=["tests"])
            run = DaemonClient(home).submit_and_follow(
                RunRequest(plan_root=project, filters=Filters(kinds=["hardware"])),
                lambda k, data: None,
            )
            assert run["outcome"] == "passed", run
            assert held and all(held), held  # still the attempt's, past the timeout
            assert "revoked" not in caplog.text
            assert d.state.active_leases() == []  # and released at its end
    finally:
        d.stop()


def _unit_only(project: Path) -> Filters:
    return Filters(tests=["unit"])


def test_without_local_runs_a_job_waits_for_a_worker_then_is_unschedulable(project, home):
    from hillab.sched.client import DaemonClient

    d = _daemon(home, free_port(), local=False, wait="1s")
    d.start()
    try:
        run = DaemonClient(home).submit_and_follow(
            RunRequest(plan_root=project, filters=_unit_only(project)), lambda k, data: None
        )
        (rec,) = _records(home, run)
        assert rec.status == "broken"
        assert [dg.code for dg in rec.diagnoses] == ["no_worker"]
        assert "that runs sims" in rec.diagnoses[0].message
    finally:
        d.stop()


def test_without_local_runs_a_worker_takes_the_job(project, home, tmp_path):
    from hillab.sched.client import DaemonClient

    port = free_port()
    d = _daemon(home, port, local=False, wait="30s")
    d.start()
    try:
        with loopback_agent(
            Inventory(),
            tmp_path / "w1",
            name="w1",
            tunnel=False,
            runs=["sims"],
            coordinator=f"http://127.0.0.1:{port}",
        ) as worker:
            _register(d, worker, runs=["sims"])
            run = DaemonClient(home).submit_and_follow(
                RunRequest(plan_root=project, filters=_unit_only(project)), lambda k, data: None
            )
            (rec,) = _records(home, run)
            assert rec.status == "passed", rec
            assert rec.environment.get("worker") == "w1"
    finally:
        d.stop()


def test_without_local_runs_an_attempt_no_worker_takes_never_runs_here(
    project, home, tmp_path, monkeypatch
):
    """A worker was there when the job was scheduled, but none takes the attempt (it went away,
    or serves only other labs): the attempt is broken, never run on the coordinator."""
    from hillab.sched.client import DaemonClient

    monkeypatch.setattr(job_attempts, "worker_for", lambda eng, p, js, leased, proxied: None)
    port = free_port()
    d = _daemon(home, port, local=False, wait="30s")
    d.start()
    try:
        with loopback_agent(
            Inventory(),
            tmp_path / "w1",
            name="w1",
            tunnel=False,
            runs=["sims"],
            coordinator=f"http://127.0.0.1:{port}",
        ) as worker:
            _register(d, worker, runs=["sims"])
            run = DaemonClient(home).submit_and_follow(
                RunRequest(plan_root=project, filters=_unit_only(project)), lambda k, data: None
            )
            (rec,) = _records(home, run)
            assert rec.status == "broken", rec
            assert [(dg.code, dg.kind) for dg in rec.diagnoses] == [("no_worker", "info")]
            assert "execution.local is false" in rec.diagnoses[0].message
            assert not rec.environment.get("worker")
    finally:
        d.stop()


@pytest.mark.plugin("workers")
def test_without_local_runs_a_whole_run_goes_to_workers(project, home, local_lab, tmp_path):
    """Builds too (decision 0015): the daemon runs no build, test or simulation itself."""
    from hillab.sched.client import DaemonClient

    port = free_port()
    d = _daemon(home, port, local=False, wait="30s")
    d.start()
    try:
        with (
            loopback_agent(local_lab, tmp_path / "bench", tunnel=False) as bench,
            loopback_agent(
                Inventory(),
                tmp_path / "w1",
                name="w1",
                tunnel=False,
                builds=["command"],
                runs=["tests", "sims"],
                coordinator=f"http://127.0.0.1:{port}",
            ) as worker,
        ):
            _register(d, bench, local_lab)
            d.register_agent(
                {
                    "name": "w1",
                    "url": worker.url,
                    "key": worker.agent.key,
                    "protocol": protocol.PROTOCOL_VERSION,
                    "stations": [],
                    "builds": ["command"],
                    "runs": ["tests", "sims"],
                }
            )
            run = DaemonClient(home).submit_and_follow(
                RunRequest(plan_root=project), lambda k, data: None
            )
            assert run["outcome"] == "passed", run
            recs = _records(home, run)
            assert {r.kind for r in recs} == {"build", "test"}
            for r in recs:
                where = r.environment.get("worker") or r.environment.get("agent")
                assert where == "w1", (r.test_id, r.environment)
            # the builds' images came back by hash: the lab test flashed them
            assert all(r.artifact for r in recs if r.kind == "build")
            assert not (home.work / "attempts").exists() or not any(
                (home.work / "attempts").iterdir()
            ), "the daemon laid out an attempt itself"
    finally:
        d.stop()


def test_a_worker_registers_what_it_takes_through_the_api(home):
    """Bench finding: the API's registration model kept only builds and holds, so a real
    worker's runs and sandbox never reached the coordinator."""
    from fastapi.testclient import TestClient

    from hillab.api.app import create_app
    from hillab.api.tokens import TokenRegistry
    from hillab.home import Config
    from hillab.sched.daemon import Daemon

    d = Daemon(home, Config(), None, poll=False)
    d.start()
    try:
        _, secret = TokenRegistry(home.tokens).create("w", ["agent"])
        from hillab.remote.protocol import PROTOCOL_VERSION

        body = {
            "protocol": PROTOCOL_VERSION,
            "name": "sbx",
            "url": "http://127.0.0.1:9",
            "key": "k" * 16,
            "builds": ["command"],
            "runs": ["sims", "tests"],
            "sandbox": "podman",
            "untrusted_only": True,
        }
        client = TestClient(create_app(d, tcp=True))
        r = client.post(
            "/agents/register", json=body, headers={"Authorization": f"Bearer {secret}"}
        )
        assert r.status_code == 200, r.text
        (w,) = d.connected_workers()
        assert (w.runs, w.sandbox, w.untrusted_only) == (["sims", "tests"], "podman", True)
    finally:
        d.stop()


@pytest.mark.plugin("workers")
@pytest.mark.parametrize("why", ["busy", "breaks"])
def test_a_lab_test_goes_to_the_other_worker(project, home, local_lab, tmp_path, monkeypatch, why):
    """Issue #146: past a worker that another run keeps busy, and on a retry past one that
    couldn't run it, though that one is idle again by then."""
    from hillab.sched import builds
    from hillab.sched.client import DaemonClient
    from hillab.sched.load import BUILD

    port = free_port()
    d = _daemon(home, port)
    remote, asked = builds.remote, []

    def flaky(eng, p, js, agent, body, n):
        asked.append(agent.name)
        if why == "breaks" and agent.name == "w1":
            return "agent w1: it went away"
        return remote(eng, p, js, agent, body, n)

    monkeypatch.setattr(builds, "remote", flaky)
    if why == "busy":
        d.load.add("w1", BUILD)  # another run's build
    before = d.load.jobs()
    d.start()
    try:
        url = f"http://127.0.0.1:{port}"
        kw = {"tunnel": False, "runs": ["tests"], "coordinator": url}
        with (
            loopback_agent(local_lab, tmp_path / "bench", tunnel=False) as bench,
            loopback_agent(Inventory(), tmp_path / "w1", name="w1", **kw) as w1,
            loopback_agent(Inventory(), tmp_path / "w2", name="w2", **kw) as w2,
        ):
            _register(d, bench, local_lab)
            _register(d, w1, runs=["tests"])
            _register(d, w2, runs=["tests"])
            run = DaemonClient(home).submit_and_follow(
                RunRequest(plan_root=project, filters=Filters(kinds=["hardware"])),
                lambda k, data: None,
            )
            assert run["outcome"] == "passed", (run, asked)
            tests = [r for r in _records(home, run) if r.kind == "test"]
            assert {r.environment.get("worker") for r in tests if r.status == "passed"} == {"w2"}
            assert ("w1" in asked) == (why == "breaks"), asked
            assert d.load.jobs() == before  # its own jobs are off the count again
    finally:
        d.stop()
