"""Decision 0015, sections 1 and 2: workers take test attempts and simulations from the daemon.

A worker is a loopback agent with no stations that takes ``tests`` and ``sims``. Lab tests on it
reach their stations through the daemon's station proxy (over TCP, with the attempt's token);
with ``execution.local: false`` the daemon runs nothing itself and a job no worker takes waits,
then is unschedulable.
"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from jigworks.home import ApiConfig, Config, ExecutionConfig, HealthConfig
from jigworks.plan.compile import Filters
from jigworks.records.writer import ResultsTree
from jigworks.remote import protocol
from jigworks.remote.agent import station_json
from jigworks.sched import job_attempts
from jigworks.sched.daemon import Daemon
from jigworks.sched.engine import RunRequest
from jigworks.station.inventory import Inventory
from tests.conftest import FIXTURES
from tests.helpers.agent import loopback_agent


@pytest.fixture
def local_lab(fake_lab):
    return Inventory.load(FIXTURES / "fake_lab")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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
    from jigworks.sched.client import DaemonClient

    port = _free_port()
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


def _unit_only(project: Path) -> Filters:
    return Filters(tests=["unit"])


def test_without_local_runs_a_job_waits_for_a_worker_then_is_unschedulable(project, home):
    from jigworks.sched.client import DaemonClient

    d = _daemon(home, _free_port(), local=False, wait="1s")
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
    from jigworks.sched.client import DaemonClient

    port = _free_port()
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
    from jigworks.sched.client import DaemonClient

    monkeypatch.setattr(job_attempts, "worker_for", lambda eng, p, js, leased, proxied: None)
    port = _free_port()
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
    from jigworks.sched.client import DaemonClient

    port = _free_port()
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

    from jigworks.api.app import create_app
    from jigworks.api.tokens import TokenRegistry
    from jigworks.home import Config
    from jigworks.sched.daemon import Daemon

    d = Daemon(home, Config(), None, poll=False)
    d.start()
    try:
        _, secret = TokenRegistry(home.tokens).create("w", ["agent"])
        from jigworks.remote.protocol import PROTOCOL_VERSION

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
