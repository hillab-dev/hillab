"""The demo's power and response tests (examples/zephyr-hil-demo/tests/hil/) on the fake lab, with
the plan entry, limits and gate commented in the example's hillab.yaml (criterion 6 without
the hardware): a board that sleeps passes; one whose sleep is broken fails the power gate, with
the current trace attached."""

from __future__ import annotations

import re
import shutil
import sys
import textwrap
from pathlib import Path

import pytest

from hillab.plan.compile import Filters
from hillab.records.writer import ResultsTree
from hillab.sched.engine import Engine, RunRequest
from hillab.station.drivers.fake import FakeBoard
from hillab.station.inventory import Inventory
from tests.helpers.agent import loopback_agent
from tests.helpers.project import plan_text
from tests.integration.test_remote import no_idle_canary

ROOT = Path(__file__).parents[2]
DEMO = ROOT / "examples" / "zephyr-hil-demo"
FIXTURES = ROOT / "tests" / "fixtures"


def commented_entry(test_id: str) -> str:
    """A test's plan entry, as commented in the demo's hillab.yaml."""
    lines = (DEMO / "hillab.yaml").read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip() == f"#   - id: {test_id}")
    block = []
    for ln in lines[start:]:
        if ln.strip() == "#":
            break
        block.append(ln.split("#", 1)[1][1:] if "# " in ln else "")
    text = textwrap.dedent("\n".join(block)) + "\n"
    assert text.startswith(f"- id: {test_id}"), text
    return textwrap.indent(text, "  ")


@pytest.fixture
def local_lab(fake_lab):
    return Inventory.load(FIXTURES / "fake_lab")  # never behind the suite's own agent


@pytest.fixture
def demo_project(project: Path) -> Path:
    (project / "tests" / "hil").mkdir(parents=True)
    for name in ("conftest.py", "test_power.py", "test_response.py"):
        shutil.copy(DEMO / "tests" / "hil" / name, project / "tests" / "hil" / name)
    # The same for the script's 100 ms wait for the LED edge: a CI runner can stall that long.
    script = project / "tests" / "hil" / "test_response.py"
    text = script.read_text()
    assert 'timeout="100ms"' in text
    script.write_text(text.replace('timeout="100ms"', 'timeout="2s"'))
    gates = (
        "gates:\n  - id: power\n    tests: [power]\n    rule: passed\n"
        "  - id: idle-drift\n    measurement: idle_current\n    test: power\n"
        '    rule: "delta_pct <= 10"\n'
    )
    # The demo's 10 ms response limit is for a board; the fake lab's 5 ms echo takes thread
    # wake-ups on top, tens of ms on a loaded CI runner. Keep the marginal line, widen the max.
    response = commented_entry("response").replace("max: 10ms,", "max: 1s,")
    assert "max: 1s," in response
    entries = commented_entry("power") + response
    (project / "hillab.yaml").write_text(
        plan_text(Path(sys.executable).as_posix(), extra_tests=entries, gates=gates)
    )
    for name in ("nrf-a", "nrf-b"):  # the demo firmware, as far as the test sees it
        FakeBoard(name).update(
            boot_lines=["app ready", "demo:~$ "],
            responses={r"^idle 4": "idle 4s\nawake", r"^button_echo on": "button_echo on"},
        )
    return project


def run_test(project: Path, home, inventory, test_id: str):
    engine = Engine(home, no_idle_canary(), inventory=inventory)
    run = engine.execute(
        engine.prepare(
            RunRequest(plan_root=project, filters=Filters(kinds=["hardware"], tests=[test_id]))
        )
    )
    tree = ResultsTree(home.results)
    recs = [
        r
        for r in (tree.read_record(p) for p in tree.records(run.run_id))
        if r.kind == "test" and r.test_id.endswith(test_id)
    ]
    # one attempt: a second means that the station failed the first, so say how
    assert len(recs) == 1, [
        (r.attempt, r.station_id, r.status, r.message, [(d.code, d.message) for d in r.diagnoses])
        for r in recs
    ]
    return run, recs[0]


def run(project: Path, home, inventory, current: str):
    for name in ("nrf-a", "nrf-b"):
        FakeBoard(name).update(current=current)
    run, rec = run_test(project, home, inventory, "power")
    [gate] = [g for g in run.gates if g.id == "power"]
    return run, rec, gate


def check(project: Path, home, inventory) -> None:
    _, ok, gate = run(project, home, inventory, "5uA")
    assert ok.status == "passed", (ok.status, ok.diagnoses, ok.message)
    m = ok.measurement(None, "idle_current")
    assert m is not None and m.value == pytest.approx(5e-6, rel=0.05)
    assert m.limit_source == "plan" and not m.is_marginal
    assert gate.result == "passed"
    # a push that breaks sleep (the console UART left running): the power gate fails
    run_rec, bad, gate = run(project, home, inventory, "600uA")
    assert bad.status == "failed" and gate.result == "failed" and run_rec.outcome == "failed"
    assert [(d.code, d.kind) for d in bad.diagnoses] == [("limit_exceeded", "code")]
    # in the measurement's unit: "idle_current=612.3uA outside limits (plan)"
    assert re.match(r"idle_current=\d+(\.\d+)?uA outside limits", bad.diagnoses[0].message)
    trace = [a for p in bad.phases for a in p.attachments if a.endswith("meter-1.csv")]
    assert trace, "the current trace is attached to the failing test"
    assert [a for p in bad.phases for a in p.series_started_at] == trace
    # ...and drawn on the run's report page, with the limit it broke
    from hillab.records.index import Index
    from hillab.report.generate import generate

    generate(home, Index.rebuild(home.index_location, home.results), home.config())
    page = (home.report_dir / "runs" / f"{run_rec.run_id}.html").read_text()
    assert "<h2>Traces</h2>" in page and "<polygon" in page and "&lt;= 30uA" in page
    found = re.search(
        r'href="([^"]*attachments/test_power\.py_test_idle_current/meter-1\.csv)">meter-1\.csv',
        page,
    )
    assert found and found[1].startswith("../files/")  # a copy inside the report's folder
    assert (home.report_dir / "runs" / found[1]).resolve().is_file()


def test_power_example_on_a_local_station(demo_project, home, local_lab):
    check(demo_project, home, local_lab)


def test_power_example_through_an_agent(demo_project, home, local_lab, tmp_path):
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        check(demo_project, home, lb.inventory)


def test_idle_current_drift_gate(demo_project, home, local_lab):
    """Idle current up 30% on the next commit: inside the 30uA limit, so the test passes, but
    the drift gate against the last run on the branch fails."""
    from hillab.home import Config, HealthConfig
    from hillab.records.index import Index
    from tests.integration.test_gates_report import commit, git

    git(demo_project, "init", "-q", "-b", "main")
    commit(demo_project, "one")

    def push(current: str):
        for name in ("nrf-a", "nrf-b"):
            FakeBoard(name).update(current=current)
        cfg = Config(health=HealthConfig(canary_idle=None))
        engine = Engine(home, cfg, inventory=local_lab, index=Index(home.index_location))
        filters = Filters(kinds=["hardware"], tests=["power"])
        run = engine.execute(
            engine.prepare(RunRequest(plan_root=demo_project, event="push", filters=filters))
        )
        [gate] = [g for g in run.gates if g.id == "idle-drift"]
        return run, gate

    first, g = push("5uA")
    assert g.result == "passed" and g.notes == ["hw@nrf52840dk/nrf52840: no_baseline"], g
    commit(demo_project, "two")
    second, g = push("6.5uA")
    assert second.baseline_run == first.run_id
    assert [j.status for j in second.jobs if j.kind == "test"] == ["passed"]
    assert g.result == "failed" and second.outcome == "failed", g
    assert re.match(
        r"hw@nrf52840dk/nrf52840: idle_current=6\.\d+uA \(baseline [45]\.\d+uA\) "
        r"delta_pct=\+[23]\d\.\d\d% -> FAIL",
        g.details[0],
    ), g.details


def check_response(project: Path, home, inventory) -> None:
    """The fake lab's gpio echoes button to LED after 5 ms: inside the (widened) limit, past
    the 1 ms marginal line."""
    _, rec = run_test(project, home, inventory, "response")
    assert rec.status == "passed", (rec.status, rec.diagnoses, rec.message)
    m = rec.measurement(None, "button_to_led_max")
    p50 = rec.measurement(None, "button_to_led_p50")
    assert m is not None and p50 is not None and m.limit_source == "plan" and m.is_marginal
    assert 0.004 < p50.value < 0.5, p50.value  # 5 ms, plus thread wake-ups
    assert any(a.endswith("button_to_led.csv") for p in rec.phases for a in p.attachments)


@pytest.mark.fine_clock
def test_response_example_on_a_local_station(demo_project, home, local_lab):
    check_response(demo_project, home, local_lab)


@pytest.mark.fine_clock
def test_response_example_through_an_agent(demo_project, home, local_lab, tmp_path):
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        check_response(demo_project, home, lb.inventory)
