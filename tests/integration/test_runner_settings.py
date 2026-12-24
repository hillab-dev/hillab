"""A runner's settings in a plan (decision 0030): a test's ``with:``, checked by ``hillab check``
against the runner's ``Settings`` model, reaches the runner through the attempt spec."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from hillab.home import Config, HealthConfig
from hillab.plan.check import check_plan
from hillab.plan.compile import Filters
from hillab.plan.loader import load_plan
from hillab.records.writer import ResultsTree
from hillab.runners import registry
from hillab.runners.spec import AttemptSpec
from hillab.sched.engine import Engine, RunRequest

RUNNER = """
from pydantic import BaseModel, ConfigDict


class GreetSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    greeting: str = "hello"
    times: int = 1


class GreetRunner:
    name = "greet"
    needs_station = False
    needs_entry = False
    Settings = GreetSettings

    def run(self, spec, station, record):
        s = spec.settings_as(self.Settings)
        record.message = " ".join([s.greeting] * s.times)
        record.status = "passed"
        return record


class PlainRunner:
    name = "plain"
    needs_station = False
    needs_entry = False

    def run(self, spec, station, record):
        record.status = "passed"
        return record
"""


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    """A package installed as pip would: a module and a dist-info with its entry points."""
    site = tmp_path / "site"
    (site / "greet_runner-0.1.dist-info").mkdir(parents=True)
    (site / "greet_runner.py").write_text(RUNNER)
    (site / "greet_runner-0.1.dist-info" / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: greet-runner\nVersion: 0.1\n"
    )
    (site / "greet_runner-0.1.dist-info" / "entry_points.txt").write_text(
        "[hillab.runners]\ngreet = greet_runner:GreetRunner\nplain = greet_runner:PlainRunner\n"
    )
    monkeypatch.syspath_prepend(str(site))
    old = __import__("os").environ.get("PYTHONPATH")
    monkeypatch.setenv("PYTHONPATH", str(site) + (f"{os.pathsep}{old}" if old else ""))
    registry.clear()
    yield site
    sys.modules.pop("greet_runner", None)
    registry.clear()


def add_test(project: Path, runner: str, with_: str | None) -> None:
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "tests:\n",
            f"tests:\n  - id: {runner}\n    runner: {runner}\n"
            + (f"    with: {with_}\n" if with_ is not None else "")
            + "    variants:\n      host: { provider: native_sim, target: native_sim }\n",
            1,
        )
    )


def checked(project: Path, code: str) -> list:
    lp = load_plan(project / "hillab.yaml")
    assert lp.plan is not None, lp.diagnostics
    check_plan(lp)
    return [d for d in lp.diagnostics if d.code == code]


def test_check_accepts_good_settings(plugin, project):
    add_test(project, "greet", "{ greeting: hi, times: 2 }")
    assert checked(project, "runner_settings") == []


def test_check_reports_a_bad_value_with_the_test_runner_and_line(plugin, project):
    add_test(project, "greet", "{ greeting: hi, times: twice }")
    errs = checked(project, "runner_settings")
    assert len(errs) == 1
    d = errs[0]
    assert d.severity == "error"
    assert d.message.startswith("test 'greet': runner 'greet': with.times: ")
    assert d.file and d.file.endswith("hillab.yaml")
    text = (project / "hillab.yaml").read_text().splitlines()
    assert d.line is not None and "times: twice" in text[d.line - 1]


def test_check_reports_a_setting_the_runner_does_not_have(plugin, project):
    add_test(project, "greet", "{ greting: hi }")
    (err,) = checked(project, "runner_settings")
    assert "with.greting: not a setting (settings: greeting, times)" in err.message


def test_check_reports_settings_for_a_runner_without_a_settings_model(plugin, project):
    add_test(project, "plain", "{ anything: 1 }")
    (err,) = checked(project, "runner_settings")
    assert "runner 'plain': with: takes no settings" in err.message
    add_test(project, "greet", None)  # no with: and every setting has a default
    assert len(checked(project, "runner_settings")) == 1


def test_check_reports_an_unknown_runner_not_its_settings(project):
    add_test(project, "greet", "{ greeting: hi }")
    registry.clear()
    assert checked(project, "runner_settings") == []
    (err,) = checked(project, "unknown_runner")
    assert "runner 'greet' is not installed" in err.message


def test_settings_reach_the_runner_with_their_defaults(plugin, project, home, fake_lab):
    add_test(project, "greet", "{ greeting: hi, times: 2 }")
    engine = Engine(home, Config(health=HealthConfig(canary_idle=None)), inventory=fake_lab)
    run = engine.execute(
        engine.prepare(RunRequest(plan_root=project, filters=Filters(tests=["greet"])))
    )
    job = next(j for j in run.jobs if j.key.startswith("test:greet"))
    assert job.status == "passed", (job.reason, job.diagnoses)
    tree = ResultsTree(home.results)
    rec = next(
        tree.read_record(p) for p in tree.records(run.run_id) if f"/{job.job_id}/" in p.as_posix()
    )
    assert rec.message == "hi hi"


def spec(tmp_path: Path, settings: dict) -> AttemptSpec:
    return AttemptSpec(
        run_id="r1",
        job_id="j1",
        job_key="test:greet:host",
        attempt=1,
        attempt_dir=str(tmp_path / "attempt"),
        results_root=str(tmp_path),
        plan_root=str(tmp_path),
        plan_name="p",
        test={"id": "greet", "runner": "greet"},
        variant="host",
        provider="native_sim",
        settings=settings,
    )


def test_settings_survive_the_spec_json(plugin, tmp_path):
    s = AttemptSpec.model_validate_json(spec(tmp_path, {"greeting": "yo"}).model_dump_json())
    from greet_runner import GreetSettings  # type: ignore[import-not-found]

    assert s.settings_as(GreetSettings) == GreetSettings(greeting="yo", times=1)


def test_a_worker_whose_runner_refuses_the_settings_records_broken(plugin, tmp_path):
    from hillab.sched.attempt import execute

    rec = execute(spec(tmp_path, {"times": "many"}))
    assert rec.status == "broken"
    (d,) = rec.diagnoses
    assert d.code == "bad_settings" and d.kind == "test"
    assert d.message.startswith("runner 'greet': with.times: ")
