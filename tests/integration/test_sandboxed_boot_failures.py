"""Issue 243: a sandboxed test says that its board didn't boot, or went silent. A trusted run is
believed, so the job gets its second try and the canaries decide; an approved fork commit isn't."""

from __future__ import annotations

import contextlib

import pytest

from hillab.home import Config, ExecutionConfig, HealthConfig
from hillab.plan.compile import Filters
from hillab.sched.engine import Engine, RunRequest
from hillab.station.drivers.fake import FakeBoard
from tests.helpers.agent import loopback_agent
from tests.helpers.sandbox import engine_kwargs

BOARDS = ("nrf-a", "nrf-b")
STATIONS = [f"fake-bench/{b}" for b in BOARDS]
FAULTS = {
    "never boots": ({"banner": "\x00garbage", "boot_lines": []}, "boot_failure_confirmed"),
    "hangs": ({"responses": {}}, "hang_confirmed"),
}


def _run(project, home, lab, trust: str):
    """The hardware test's job, run in a fake sandbox against boards behind an agent."""
    with contextlib.ExitStack() as stack:
        bench = stack.enter_context(loopback_agent(lab, home.root.parent / "bench", tunnel=False))
        kw = stack.enter_context(engine_kwargs(home.root.parent / "wk"))
        worker = kw.pop("worker")
        worker.sandbox.cfg.trusted = True
        cfg = Config(
            health=HealthConfig(canary_idle=None),
            execution=ExecutionConfig(local=trust != "trusted"),
        )
        engine = Engine(home, cfg, inventory=bench.inventory, **kw)
        record = engine.execute(
            engine.prepare(
                RunRequest(plan_root=project, filters=Filters(kinds=["hardware"]), trust=trust)
            )
        )
        assert worker.sandbox.backend.argvs, "the test didn't run in the sandbox"
        states = {engine.stations.state(s) for s in STATIONS}
    return next(j for j in record.jobs if j.key.startswith("test:smoke:hw")), record, states


@pytest.mark.parametrize("fault", FAULTS)
def test_a_trusted_run_is_retried_and_confirmed(project, home, fake_lab, fault):
    settings, confirmed = FAULTS[fault]
    for b in BOARDS:
        FakeBoard(b).update(**settings)
    hw, record, states = _run(project, home, fake_lab, "trusted")
    assert (hw.status, hw.attempts) == ("failed", 2), (hw.reason, hw.diagnoses)
    assert confirmed in hw.diagnoses and record.outcome == "failed"
    assert states == {"ready"}  # both canaries passed


def test_a_trusted_run_without_canaries_stays_broken(project, home, fake_lab):
    for b in BOARDS:
        FakeBoard(b).update(**FAULTS["never boots"][0])
    for s in STATIONS:
        fake_lab.get(s).canary = None
    hw, _, _ = _run(project, home, fake_lab, "trusted")
    assert (hw.status, hw.attempts) == ("broken", 2), (hw.reason, hw.diagnoses)
    assert hw.reason == (
        f"can't tell the board from the firmware: no canary on {', '.join(STATIONS)}"
    )


@pytest.mark.parametrize("fault", FAULTS)
def test_an_approved_fork_commit_is_not_believed(project, home, fake_lab, fault):
    for b in BOARDS:
        FakeBoard(b).update(**FAULTS[fault][0])
    hw, _, states = _run(project, home, fake_lab, "approved")
    assert (hw.status, hw.attempts) == ("broken", 1), (hw.reason, hw.diagnoses)
    assert states == {"ready"}
