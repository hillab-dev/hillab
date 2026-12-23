"""A two-node topology on the lab: one station per role, leased together, each node flashed
with its own build and addressed by role (Phase 2b M4)."""

from __future__ import annotations

from hillab.plan.compile import Filters
from hillab.sched.engine import Engine, RunRequest
from hillab.station.inventory import AgentRef, Inventory
from tests.integration.test_remote import no_idle_canary
from tests.integration.test_run import records, run

PAIR_TEST = """\
from hillab import phase, test


@phase(kind="setup")
def flash(t):
    for role in ("central", "peripheral"):
        node = t.node(role)
        node.power.cycle()
        node.flash(node.image)
        node.console.expect(r"\\\\*\\\\*\\\\* Booting Zephyr", timeout="5s")


@phase
def talk(t):
    for role in ("central", "peripheral"):
        t.node(role).console.send("ping\\\\n")
        t.node(role).console.expect("pong", timeout="5s")
    assert t.station.node("central") is not t.station.node("peripheral")


test = test("pair", phases=[flash, talk])
"""


def _project(project, requires: str, extra_node: bool = False, same_host: bool = False) -> None:
    plan = (project / "hillab.yaml").read_text()
    plan = plan.replace(
        "tests:\n",
        "topologies:\n"
        "  pair:\n"
        "    nodes:\n"
        "      - { role: central, build: app }\n"
        "      - { role: peripheral, build: app }\n"
        + ("      - { role: observer, build: app }\n" if extra_node else "")
        + ("    same_host: true\n" if same_host else "")
        + "tests:\n",
        1,
    ) + (
        "  - id: pair\n"
        "    topology: pair\n"
        "    entry: tests/pair.py:test\n"
        "    timeout: 30s\n"
        "    variants:\n"
        f"      hw: {{ provider: lab, requires: {requires} }}\n"
    )
    (project / "hillab.yaml").write_text(plan)
    (project / "tests" / "pair.py").write_text(PAIR_TEST)


def test_two_roles_lease_two_stations(project, home, fake_lab):
    _project(
        project,
        "[{ role: central, board: nrf52840dk }, { role: peripheral, board: nrf52840dk }]",
    )
    record, _, _ = run(project, home, fake_lab, filters=Filters(tests=["pair"]))
    (rec,) = [r for r in records(home, record.run_id) if r.test_id == "demo/pair"]
    assert rec.status == "passed", (rec.message, [(d.code, d.message) for d in rec.diagnoses])
    stations = rec.environment["stations"]
    assert set(stations) == {"central", "peripheral"}
    assert sorted(stations.values()) == ["fake-bench/nrf-a", "fake-bench/nrf-b"]
    assert {"attachments/console-central.log", "attachments/console-peripheral.log"} <= set(
        rec.attachments
    )


def _job(project, home, fake_lab):
    record, _, _ = run(project, home, fake_lab, filters=Filters(tests=["pair"]))
    return next(j for j in record.jobs if j.key.startswith("test:pair"))


def test_a_role_no_station_matches_is_unschedulable(project, home, fake_lab):
    _project(project, "[{ role: central }, { role: peripheral, radio: wifi }]")
    job = _job(project, home, fake_lab)
    assert (job.status, job.reason) == ("broken", "unschedulable"), (job.status, job.reason)


def test_more_roles_than_stations_is_unschedulable(project, home, fake_lab):
    _project(project, "{ board: nrf52840dk }", extra_node=True)
    job = _job(project, home, fake_lab)
    assert (job.status, job.reason) == ("broken", "unschedulable"), (job.status, job.reason)


def test_multi_station_jobs_and_single_jobs_share_the_lab(project, home, fake_lab):
    _project(
        project,
        "[{ role: central, board: nrf52840dk }, { role: peripheral, board: nrf52840dk }]",
    )
    plan = (project / "hillab.yaml").read_text()
    plan = plan.replace(
        "      hw: { provider: lab, requires: [{ role: central",
        "      again: { provider: lab, requires: { board: nrf52840dk } }\n"
        "      hw: { provider: lab, requires: [{ role: central",
    )
    (project / "hillab.yaml").write_text(plan)
    record, _, _ = run(project, home, fake_lab, filters=Filters(tests=["pair", "smoke"]))
    tests = {j.key: j.status for j in record.jobs if j.kind == "test"}
    assert set(tests.values()) == {"passed"}, tests
    assert len([k for k in tests if k.startswith("test:pair")]) == 2


def test_same_host_needs_the_stations_on_one_bench_host(project, home, fake_lab):
    _project(project, "{ board: nrf52840dk }", same_host=True)
    assert _job(project, home, fake_lab).status == "passed"
    # the same two stations, one of them now behind another host's agent
    split = Inventory(
        stations=[
            s.with_agent(AgentRef(name="elsewhere", url="http://127.0.0.1:9", key="k"))
            if s.id == "nrf-b"
            else s
            for s in fake_lab.stations
        ]
    )
    engine = Engine(home, no_idle_canary(), inventory=split)
    filters = Filters(kinds=["hardware"], tests=["pair"])
    record = engine.execute(engine.prepare(RunRequest(plan_root=project, filters=filters)))
    job = next(j for j in record.jobs if j.key.startswith("test:pair"))
    assert (job.status, job.reason) == ("broken", "unschedulable"), (job.status, job.reason)
