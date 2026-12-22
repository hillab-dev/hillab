"""The stdio provider: the simulated board, what a wrong setup says, and a test through HIL Lab,
on a toy simulator (``toysim.py``). Run from the repository's root, with the package installed:

    uv pip install -e examples/provider-stdio
    uv run --no-sync pytest examples/provider-stdio/tests
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from hillab_stdio import StdioProvider

from hillab.home import Config, HealthConfig, Home
from hillab.plan import extension_settings
from hillab.plan.compile import Filters
from hillab.records.writer import ResultsTree
from hillab.runners.spec import AttemptSpec
from hillab.sched.engine import Engine, RunRequest
from hillab.station.drivers.base import DriverError, ExpectTimeout, FlashImage
from hillab.station.providers import registry
from hillab.station.providers.base import Opening

TOYSIM = Path(__file__).with_name("toysim.py")
COMMAND = [sys.executable, "{plan}/toysim.py", "{image}"]


def opening(tmp_path: Path, **settings) -> Opening:
    shutil.copy(TOYSIM, tmp_path)
    checked = extension_settings.check(StdioProvider(), {"command": COMMAND, **settings})
    assert checked.ok, checked.errors
    spec = AttemptSpec(
        run_id="r1",
        job_id="j1",
        job_key="test:smoke:sim",
        attempt=1,
        attempt_dir=str(tmp_path / "attempt"),
        results_root=str(tmp_path),
        plan_root=str(tmp_path),
        plan_name="p",
        test={"id": "smoke", "runner": "hillab", "entry": "smoke.py:test"},
        variant="sim",
        provider="stdio",
        target="toy",
    )
    return Opening(spec, tmp_path / "attempt" / "attachments", checked.settings)


def firmware(tmp_path: Path, version: int = 1) -> FlashImage:
    path = tmp_path / f"v{version}.elf"
    path.write_text(f"boot=ready v{version}\nping=pong\n", encoding="utf-8")
    return FlashImage.from_file(path)


@pytest.fixture
def board(tmp_path):
    opened = StdioProvider().open(opening(tmp_path))
    yield opened.handle.nodes["dut"]
    opened.handle.close()
    assert opened.stop is not None and opened.stop() == []


def test_it_boots_with_power_and_an_image_and_answers(board, tmp_path):
    board.power.on()
    assert board.console.output == ""  # nothing to run yet
    board.flash(firmware(tmp_path))
    board.console.expect("ready v1", timeout=10)
    board.console.send("ping\n")
    board.console.expect("pong", timeout=10)
    log = tmp_path / "attempt" / "attachments" / "console-dut.log"
    assert "ready v1" in log.read_text(encoding="utf-8")


def test_flashing_and_power_cycling_boot_it_again(board, tmp_path):
    board.power.on()
    board.flash(firmware(tmp_path))
    board.console.expect("ready v1", timeout=10)
    board.flash(firmware(tmp_path, version=2))
    board.console.expect("ready v2", timeout=10)
    board.power.cycle()
    board.console.expect("ready v2", timeout=10)


def test_a_board_thats_off_cant_be_sent_to(board, tmp_path):
    board.power.on()
    board.flash(firmware(tmp_path))
    board.power.off()
    with pytest.raises(DriverError) as e:
        board.console.send("ping\n")
    assert e.value.code == "not_supported"


def test_firmware_that_crashes_is_silent_not_a_driver_error(board, tmp_path):
    board.power.on()
    board.flash(firmware(tmp_path))
    board.console.expect("ready", timeout=10)
    board.console.send("crash\n")
    for _ in range(3):
        with pytest.raises(ExpectTimeout):  # failed: the code's fault, not the lab's
            board.console.send("ping\n")
            board.console.expect("pong", timeout=0.3)
    board.power.cycle()
    board.console.expect("ready", timeout=10)


def test_stop_leaves_nothing_running(tmp_path):
    ctx = opening(tmp_path, command=["sh", "-c", "echo pid $$; sleep 60 & wait; : {image}"])
    opened = StdioProvider().open(ctx)
    board = opened.handle.nodes["dut"]
    board.power.on()
    board.flash(firmware(tmp_path))
    pid = int(board.console.expect(r"pid (\d+)\n", timeout=10).group(1))
    opened.handle.close()
    assert opened.stop is not None and opened.stop() == []
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert not ctx.workdir("stdio").exists()


def test_a_wrong_setup_says_what_is_missing(board, tmp_path):
    with pytest.raises(DriverError, match="no-such-sim not found on PATH") as e:
        StdioProvider().open(opening(tmp_path, command=["no-such-sim", "{image}"]))
    assert e.value.code == "sim_setup_failed"
    (tmp_path / "app.hex").write_text("", encoding="utf-8")
    with pytest.raises(DriverError, match=r"no \*\.elf file"):
        board.flash(FlashImage.from_file(tmp_path / "app.hex"))


def test_settings_are_checked():
    def errors(settings: dict) -> list:
        return [loc for loc, _ in extension_settings.check(StdioProvider(), settings).errors]

    assert errors({"command": ["sim", "{image}"]}) == []
    assert errors({}) == [("command",)]
    assert errors({"command": ["sim"]}) == [("command",)]  # no {image}


PLAN = """\
schema_version: "1"
name: demo
builds:
  - id: app
    targets: [toy]
    artifacts: ["*.fw"]
    command: cp app.fw "$HILLAB_BUILD_DIR/"
tests:
  - id: smoke
    build: app
    entry: smoke.py:test
    variants:
      sim:
        provider: stdio
        with: { command: %s, image: .fw }
"""
SMOKE = """\
from hillab import phase, test


@phase
def ping(t):
    t.dut.power.on()
    t.dut.flash(t.artifact)
    t.dut.console.expect("ready", timeout="10s")
    t.dut.console.send("ping\\n")
    t.dut.console.expect("pong", timeout="2s")


test = test("smoke", phases=[ping])
"""


@pytest.mark.parametrize(("answer", "status"), [("pong", "passed"), ("nope", "failed")])
def test_a_test_through_hil_lab(tmp_path, answer, status):
    registry.registry.clear()
    if "stdio" not in registry.names():
        pytest.skip("the package isn't installed (uv pip install -e examples/provider-stdio)")
    root = tmp_path / "proj"
    root.mkdir()
    shutil.copy(TOYSIM, root)
    (root / "app.fw").write_text(f"boot=ready\nping={answer}\n", encoding="utf-8")
    (root / "smoke.py").write_text(SMOKE, encoding="utf-8")
    (root / "hillab.yaml").write_text(PLAN % json.dumps(COMMAND), encoding="utf-8")
    home = Home.resolve(tmp_path / "home").ensure()
    engine = Engine(home, Config(health=HealthConfig(canary_idle=None)))
    run = engine.execute(engine.prepare(RunRequest(plan_root=root, filters=Filters())))
    (job,) = [j for j in run.jobs if j.key.startswith("test:")]
    tree = ResultsTree(home.results)
    records = [tree.read_record(p) for p in tree.records(run.run_id)]
    record = next(r for r in records if r.kind == "test")
    assert job.status == status, (job.reason, record.message, record.diagnoses)
    assert record.provider == "stdio"
