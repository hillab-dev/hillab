"""The coordinator waits as long as a board's own limits let an operation take (#200)."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from hillab.remote import client, waits, workerclient
from hillab.remote.workerclient import RemoteJobFailed, run_job
from hillab.station.inventory import AgentRef, Station
from hillab.station.linux import boot_limits


def _station(flash: dict, canary: dict | None = None, boot: dict | None = None) -> Station:
    return Station.model_validate(
        {
            "id": "s1",
            "lab": "bench",
            "canary": canary,
            "devices": [{"target": "t", "flash": flash, **({"boot": boot} if boot else {})}],
        }
    )


FASTBOOT = {"driver": "fastboot"}
CANARY = {"image": "a.wic", "expect": "ok"}


def test_a_flash_is_waited_for_longer_than_its_drivers_timeout():
    default = waits.flash_wait(_station(FASTBOOT).devices[0])
    longer = waits.flash_wait(_station({**FASTBOOT, "timeout": 1800}).devices[0])
    assert default > 900
    assert longer > 1800
    assert longer - default == 900  # the setting, over the driver's default
    # a driver with no timeout of its own, and one this machine doesn't have
    assert waits.flash_wait(_station({"driver": "fake"}).devices[0]) == waits.OP_S
    assert waits.flash_wait(_station({"driver": "theirs"}).devices[0]) == waits.OP_S
    assert waits.flash_wait(_station({"driver": "theirs", "timeout": 60}).devices[0]) == 960


def test_a_canary_is_waited_for_as_long_as_its_flash_and_boot_may_take():
    plain = waits.canary_wait(_station({"driver": "fake"}, {**CANARY, "timeout": "20s"}))
    assert plain == waits.CANARY_S + 20
    linux = waits.canary_wait(_station(FASTBOOT, CANARY))
    assert linux > 900 + sum(boot_limits())
    slow = waits.canary_wait(_station(FASTBOOT, CANARY, {"login_timeout": "20m"}))
    assert slow - linux == 20 * 60 - 300


def test_the_canary_and_flash_requests_carry_those_waits(monkeypatch, tmp_path):
    asked: list[tuple[str, float]] = []

    def request(self, method, path, body=None, **kw):
        asked.append((path, kw["timeout"]))
        return {"ok": True, "message": "", "duration_s": 1}

    monkeypatch.setattr(client.AgentClient, "request", request)
    st = _station(FASTBOOT, CANARY).with_agent(AgentRef(name="a", url="http://x", key="k"))
    assert client.remote_canary(st, tmp_path / "c")[0]
    assert asked == [("/stations/bench~s1/canary", waits.canary_wait(st))]

    calls: list[tuple] = []
    lease = SimpleNamespace(call=lambda *a: calls.append(a))
    node = client.RemoteNode(lease, "dut", st.devices[0], {}, None, None)  # type: ignore[arg-type]
    node.erase = lambda: node._flash_call("erase")  # type: ignore[method-assign]
    node.erase()
    assert calls[0][2] == waits.flash_wait(st.devices[0])


@pytest.mark.parametrize(
    ("header", "want"),
    [
        (None, 1000),
        ("2000", 2100),
        ("5", 1000),
        ("nan", 1000),
        ("inf", 1000),
        ("-1", 1000),
        ("soon", 1000),
        ("1e12", waits.MAX_WAIT_S + waits.HOP_S),
    ],
)
def test_a_proxy_waits_a_little_longer_than_its_caller(header, want):
    assert waits.proxy_wait(header) == want


# ------------------------------------------------------------------ a worker's jobs
class _Worker:
    """A worker whose job goes through ``states``, one per poll (the last one stays)."""

    name = "w1"

    def __init__(self, *states: str):
        self.states = list(states)
        self.cancelled = False

    def client(self):
        return self

    def request(self, method, path, body=None):
        if path == "/jobs":
            return {"id": "j-1"}
        if path.endswith("/cancel"):
            self.cancelled = True
            return {}
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return {"state": state, "record": {"n": 1} if state == "done" else None}


@pytest.fixture
def clock(monkeypatch):
    """Time that only the wait between polls moves, so a slow machine's stalls don't count."""
    now = SimpleNamespace(t=0.0)

    def sleep(s: float) -> None:
        now.t += s

    monkeypatch.setattr(workerclient, "POLL_S", 1.0)
    monkeypatch.setattr(workerclient, "time", SimpleNamespace(monotonic=lambda: now.t, sleep=sleep))
    return now


def test_the_wait_for_a_workers_slot_doesnt_count(clock):
    w = _Worker(*["queued"] * 10, *["running"] * 2, *["preparing"] * 10, "running", "done")
    assert run_job(w, {}, 5) == {"n": 1}  # type: ignore[arg-type]


def test_a_job_that_runs_too_long_is_given_up_on(clock):
    with pytest.raises(RemoteJobFailed, match="didn't finish"):
        run_job(_Worker("queued", "running"), {}, 5)  # type: ignore[arg-type]
    assert clock.t == 7  # queued for 1 s, then the first poll past 5 s of running


def test_a_worker_drops_a_build_cancelled_while_it_waits(tmp_path):
    from hillab.home import Home
    from hillab.service.workers.jobs import AgentJobs

    tarball = tmp_path / "src.tar"
    tarball.write_bytes(b"x")
    jobs = AgentJobs(Home(tmp_path / "home").ensure(), ["zephyr"], lambda d: tarball)
    jobs._build_slot.acquire()  # another build is running
    body = {"kind": "build", "system": "zephyr", "build_id": "app", "job_id": "j", "run_id": "r"}
    jid = jobs.start({**body, "attempt": 1, "source": "d", "target": "t"})["id"]
    assert jobs.get(jid).state == "queued"
    jobs.cancel(jid)
    deadline = time.monotonic() + 10
    while jobs.get(jid).state != "done":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    record = jobs.get(jid).record
    assert record is not None and record["status"] == "skipped"
    assert not jobs._build_slot.acquire(blocking=False)  # the other build still has its slot


def test_a_callers_wait_crosses_the_sandboxs_relay_and_the_station_proxy(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from hillab.remote import proxy
    from hillab.remote.grants import Grants
    from hillab.service.workers import relay

    st = _station(FASTBOOT).with_agent(AgentRef(name="a", url="http://x", key="k"))
    grants = Grants()
    token = grants.grant("at-1", {st.qualified_id: st}, 60)
    grant = grants.get("at-1")
    assert grant is not None
    grant.leases["l1"] = (st.qualified_id, "agents-token")
    app = FastAPI()
    proxy.add_station_proxy(app, lambda: grants)
    coordinator = TestClient(app)
    waited: dict[str, float] = {}

    def to_agent(agent, method, path, body, tok, timeout, headers=None):
        waited["proxy"] = timeout
        return 200, b"{}", "application/json", {}

    def to_coordinator(up, method, path, body, tok, timeout, headers=None):
        waited["relay"] = timeout
        r = coordinator.post(
            path, content=body, headers={"Authorization": f"Bearer {tok}", **headers}
        )
        return r.status_code, r.content, "application/json", {}

    monkeypatch.setattr(proxy, "forward", to_agent)
    monkeypatch.setattr(relay, "forward", to_coordinator)
    sandbox = TestClient(relay.relay_app("http://coordinator", "at-1", token))
    path = "/attempts/at-1/stations/bench~s1/leases/l1/nodes/dut/call"
    r = sandbox.post(path, json={}, headers={waits.WAIT_HEADER: "2700"})
    assert r.status_code == 200, r.text
    assert 2700 < waited["proxy"] < waited["relay"]
