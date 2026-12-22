"""The run log: its lines, its settings, and a run through HIL Lab. Run from the repository's
root, with the package installed:

    uv pip install -e examples/plugin-run-log
    uv run --no-sync pytest examples/plugin-run-log/tests
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hillab_runlog import RunLog, RunLogSettings, plugin
from pydantic import ValidationError

from hillab import plugins
from hillab.home import Config, HealthConfig, Home
from hillab.plan.compile import Filters
from hillab.records.models import RunRecord
from hillab.sched.engine import Engine, RunRequest

RUN = RunRecord(
    run_id="r_1",
    project="demo",
    event="manual",
    outcome="failed",
    finished_at="2026-01-02T03:04:05Z",
)


class FakeConfig:
    """The two things the plug-in reads from ``config.yaml``."""

    def __init__(self, **settings):
        self.plugins = {"runlog": settings}

    def plugin_settings(self, name: str) -> RunLogSettings:
        return RunLogSettings.model_validate(self.plugins[name])


def test_each_run_adds_a_line(tmp_path):
    log = tmp_path / "logs" / "runs.log"  # the directory is made
    config = FakeConfig(path=log)
    plugin.after_run(config, tmp_path, RUN)
    plugin.after_run(config, tmp_path, RUN.model_copy(update={"commit": "abc", "run_id": "r_2"}))
    assert log.read_text(encoding="utf-8").splitlines() == [
        "2026-01-02T03:04:05Z r_1 demo - failed",
        "2026-01-02T03:04:05Z r_2 demo abc failed",
    ]


def test_json_lines(tmp_path):
    log = tmp_path / "runs.jsonl"
    plugin.after_run(FakeConfig(path=log, format="json"), tmp_path, RUN)
    line = json.loads(log.read_text(encoding="utf-8"))
    assert line["run_id"] == "r_1" and line["outcome"] == "failed" and line["commit"] is None


def test_the_path_must_be_absolute():
    assert RunLogSettings(path=Path("~/runs.log")).path == Path.home() / "runs.log"
    with pytest.raises(ValidationError, match="must be an absolute path"):
        RunLogSettings(path=Path("runs.log"))


@pytest.fixture
def installed():
    if not any(isinstance(p, RunLog) for p in plugins.installed()):
        pytest.skip("the package isn't installed (uv pip install -e examples/plugin-run-log)")


def test_config_yaml_turns_it_on_and_its_entry_is_checked(installed, tmp_path):
    on = Config.model_validate({"plugins": {"runlog": {"path": str(tmp_path / "runs.log")}}})
    assert plugin.configured(on) and not plugin.configured(Config())
    with pytest.raises(ValidationError, match=r"plugins\.runlog\.path"):
        Config.model_validate({"plugins": {"runlog": {}}})


def run_plan(tmp_path: Path, log: Path):
    """A run of one small build, with the plug-in on, and what the engine reported."""
    root = tmp_path / "proj"
    root.mkdir()
    (root / "hillab.yaml").write_text(
        'schema_version: "1"\nname: demo\nbuilds:\n'
        "  - id: app\n    targets: [x]\n    artifacts: [app.txt]\n"
        '    command: echo hi > "$HILLAB_BUILD_DIR/app.txt"\n',
        encoding="utf-8",
    )
    config = Config(health=HealthConfig(canary_idle=None), plugins={"runlog": {"path": str(log)}})
    events = []
    engine = Engine(
        Home.resolve(tmp_path / "home").ensure(),
        config,
        listener=lambda kind, data: events.append((kind, data)),
    )
    run = engine.execute(
        engine.prepare(RunRequest(plan_root=root, filters=Filters(builds_only=True)))
    )
    return run, events


def test_a_run_through_hil_lab_is_logged(installed, tmp_path):
    log = tmp_path / "runs.log"
    run, _ = run_plan(tmp_path, log)
    (line,) = log.read_text(encoding="utf-8").splitlines()
    assert run.run_id in line.split() and line.endswith(" passed")


def test_a_log_it_cant_write_doesnt_change_the_run(installed, tmp_path):
    (tmp_path / "file").write_text("", encoding="utf-8")
    run, events = run_plan(tmp_path, tmp_path / "file" / "runs.log")
    assert run.outcome == "passed"
    assert any(k == "error" and "runlog" in d["error"] for k, d in events)
