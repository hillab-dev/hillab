"""Lease reuse (D33, decision 0012 section 7): consecutive jobs of one run that share a lease
and test the same build keep a Linux station, skipping the write; teardown (the known-good
image) still ends it.

The fake lab's stations stand in for Linux ones: the engine is told they write whole images
(only the engine: their canary stays the fake one). Each attempt's ``reuse_image`` is recorded on its way to the executor.
"""

from __future__ import annotations

import contextlib
import json

import pytest

from jigworks.home import Config, HealthConfig
from jigworks.plan.compile import Filters
from jigworks.sched import holds
from jigworks.sched import job_attempts as attempts_mod
from jigworks.sched.engine import Engine, RunRequest
from tests.conftest import REMOTE
from tests.helpers.sandbox import engine_kwargs

SECOND = """\
  - id: smoke2
    build: app
    entry: {entry}
    timeout: 30s
    share_lease: {share}
    variants:
      hw: {{ provider: lab, requires: {{ board: nrf52840dk }} }}
"""

FAILING = """\
from jigworks import phase, test


@phase
def fails(t):
    assert False, "the test's own failure"


test = test("fails", phases=[fails])
"""


@pytest.fixture
def linux_like(monkeypatch):
    monkeypatch.setattr(holds, "writes_images", lambda station: True)


@pytest.fixture
def attempts(monkeypatch):
    seen: list[tuple[str, bool]] = []
    real = attempts_mod.run_attempt

    def spy(spec, *a, **kw):
        seen.append((spec.test["id"], spec.reuse_image))
        return real(spec, *a, **kw)

    monkeypatch.setattr(attempts_mod, "run_attempt", spy)
    return seen


def _plan(project, *, share: bool = True, second: str = "tests/smoke.py:test") -> None:
    plan = project / "jigworks.yaml"
    text = plan.read_text().replace(
        "    entry: tests/smoke.py:test\n",
        f"    entry: tests/smoke.py:test\n    share_lease: {str(share).lower()}\n",
        1,
    )
    plan.write_text(text + SECOND.format(entry=second, share=str(share).lower()))


def _run(project, home, fake_lab, trust="trusted"):
    with contextlib.ExitStack() as stack:
        kw: dict = {}
        if trust != "trusted":
            # untrusted code runs only on a sandboxed worker (decision 0015): one is connected,
            # but the fake lab's boards are on this host, which untrusted code never reaches
            kw = stack.enter_context(engine_kwargs(home.root.parent / "wk"))
            kw.pop("worker")
        engine = Engine(
            home, Config(health=HealthConfig(canary_idle=None)), inventory=fake_lab, **kw
        )
        events: list[tuple[str, dict]] = []
        engine.listener = lambda k, d: events.append((k, d))
        record = engine.execute(
            engine.prepare(
                RunRequest(
                    plan_root=project,
                    filters=Filters(kinds=["hardware"]),
                    station="nrf-a",
                    trust=trust,
                )
            )
        )
    jobs = {j.test_id: j for j in record.jobs if j.kind == "test"}
    return record, jobs, [k for k, _ in events if k.startswith("lease_")], engine


def test_the_next_job_reuses_the_lease_and_teardown_still_ends_it(
    project, home, fake_lab, linux_like, attempts
):
    _plan(project)
    record, jobs, leases, engine = _run(project, home, fake_lab)
    assert record.outcome == "passed", [(j.key, j.status, j.reason) for j in record.jobs]
    first, second = (t for t, _ in attempts)
    # the first job writes its image; the second boots what's there
    assert attempts == [(first, False), (second, True)]
    assert leases == ["lease_held", "lease_reused"]
    # the known-good image once, after the last job, not after each
    assert jobs[first].known_good_writes is None
    assert jobs[second].known_good_writes == 1
    assert engine.stations.state("fake-bench/nrf-a") == "ready"
    assert engine.stations.info["fake-bench/nrf-a"].owner is None
    # the hold is a station event of its own (decision 0017, section 4.7), no state change
    history = home.stations / "fake-bench__nrf-a" / "history.jsonl"
    holds = [e for e in map(json.loads, history.read_text().splitlines()) if e["kind"] == "hold"]
    assert [(e["job_id"], e["from"] == e["to"]) for e in holds] == [(jobs[first].job_id, True)]
    # after the last job, on the ordinary path: restore, then known_good (the restoring band)
    marks = [
        (e["kind"], e.get("job_id"), e["detail"], e["from"] == e["to"])
        for e in map(json.loads, history.read_text().splitlines())
        if e["kind"] in ("restore", "known_good", "hold_end")
    ]
    assert marks == [
        ("restore", jobs[second].job_id, "known-good image after the job", True),
        ("known_good", None, "ok", True),
    ]


def test_a_failed_job_ends_sharing(project, home, fake_lab, linux_like, attempts):
    (project / "tests" / "fails.py").write_text(FAILING)
    _plan(project, second="tests/fails.py:test")
    _, jobs, leases, _ = _run(project, home, fake_lab)
    assert jobs["smoke2"].status == "failed"
    order = [t for t, _ in attempts]
    if order[0] == "smoke2":  # the failure first: no hold, the next job writes its own image
        assert not any(reuse for _, reuse in attempts) and leases == []
    else:  # the failure reused the lease; it is never handed on (nothing follows anyway)
        assert [r for _, r in attempts if r] == [True] and leases == ["lease_held", "lease_reused"]
    # a known-good write after every job that wasn't followed on its lease
    assert jobs["smoke2"].known_good_writes == 1
    assert jobs["smoke"].known_good_writes == (1 if order[0] == "smoke2" else None)


@pytest.mark.parametrize(
    ("share", "trust", "linux_station"),
    [
        (False, "trusted", True),  # the tests don't ask
        (True, "untrusted", True),  # a fork's PR: the station-poisoning control (spec)
        (True, "trusted", False),  # an MCU station: its flash takes seconds
    ],
)
def test_no_reuse_unless_every_condition_holds(
    project, home, fake_lab, attempts, monkeypatch, share, trust, linux_station
):
    if linux_station:
        monkeypatch.setattr(holds, "writes_images", lambda station: True)

    _plan(project, share=share)
    _, jobs, leases, _ = _run(project, home, fake_lab, trust=trust)
    assert not any(reuse for _, reuse in attempts) and leases == []
    if attempts:  # untrusted runs may hold hardware jobs for approval
        assert all(j.known_good_writes == 1 for j in jobs.values() if j.status != "skipped")


def test_an_engine_error_mid_job_releases_its_station(project, home, fake_lab, monkeypatch):
    # found writing these tests: a job's station was never released after an engine error, so
    # the next job waiting for it (one station: nrf-a) hung the run
    _plan(project, share=False)
    real, calls = attempts_mod.run_attempt, []

    def first_one_breaks(spec, *a, **kw):
        calls.append(spec.test["id"])
        if len(calls) == 1:
            raise RuntimeError("an engine bug")
        return real(spec, *a, **kw)

    monkeypatch.setattr(attempts_mod, "run_attempt", first_one_breaks)
    _, jobs, _, engine = _run(project, home, fake_lab)
    first, second = calls
    assert (jobs[first].status, jobs[first].reason) == ("broken", "engine_error")
    assert jobs[second].status == "passed"
    assert engine.stations.info["fake-bench/nrf-a"].owner is None


def test_an_approved_run_never_reuses_a_lease(project, home, fake_lab, monkeypatch):
    """An approved fork commit is still untrusted code: on a sandboxed worker, through an agent's
    boards, its jobs never share a lease, even where everything else would allow it."""
    import contextlib

    from tests.helpers.agent import loopback_agent

    monkeypatch.setattr(holds, "writes_images", lambda station: True)
    _plan(project, share=True)
    with contextlib.ExitStack() as stack:
        bench = stack.enter_context(
            loopback_agent(fake_lab, home.root.parent / "bench", tunnel=False)
        )
        ek = stack.enter_context(engine_kwargs(home.root.parent / "wk"))
        ek.pop("worker")
        engine = Engine(
            home, Config(health=HealthConfig(canary_idle=None)), inventory=bench.inventory, **ek
        )
        events: list[str] = []
        engine.listener = lambda k, d: events.append(k)
        record = engine.execute(
            engine.prepare(
                RunRequest(plan_root=project, filters=Filters(kinds=["hardware"]), trust="approved")
            )
        )
    jobs = [j for j in record.jobs if j.kind == "test"]
    assert [j.status for j in jobs] == ["passed", "passed"], [(j.status, j.reason) for j in jobs]
    assert not [k for k in events if k.startswith("lease_")]


@pytest.mark.skipif(REMOTE, reason="the boards are behind an agent in remote mode")
def test_untrusted_code_never_reaches_a_board_on_this_host(project, home, fake_lab):
    """A sandboxed worker is connected, but the boards are the coordinator's own: refused, with
    nothing against the boards."""
    _plan(project, share=False)
    _, jobs, _, engine = _run(project, home, fake_lab, trust="approved")
    for j in jobs.values():
        assert j.status == "broken" and j.diagnoses == ["no_worker"], (j.status, j.diagnoses)
    assert {engine.stations.state(s) for s in ("fake-bench/nrf-a", "fake-bench/nrf-b")} == {"ready"}
