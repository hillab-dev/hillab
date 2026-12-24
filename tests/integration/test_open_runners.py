"""Runners open to plug-ins (decision 0025, section 6): a runner a package registers under
``hillab.runners`` runs like a built-in one; check reports one that isn't installed."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from hillab.home import Config, HealthConfig
from hillab.plan.compile import Filters
from hillab.records.writer import ResultsTree
from hillab.runners import registry
from hillab.sched.engine import Engine, RunRequest

RUNNER = """
from hillab.records.models import CaseRecord


class EchoRunner:
    name = "echo"
    needs_station = False
    needs_entry = False

    def run(self, spec, station, record):
        words = list(spec.test.get("args") or [])
        record.cases = [CaseRecord(name="echo", children=[
            CaseRecord(name=w, status="failed" if w.startswith("!") else "passed") for w in words
        ])]
        record.status = "failed" if any(w.startswith("!") for w in words) else "passed"
        record.message = " ".join(words)
        return record


class Broken:
    name = "not-its-name"
"""


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    """A package installed as pip would: a module and a dist-info with its entry points."""
    site = tmp_path / "site"
    (site / "echo_runner-0.1.dist-info").mkdir(parents=True)
    (site / "echo_runner.py").write_text(RUNNER)
    (site / "echo_runner-0.1.dist-info" / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: echo-runner\nVersion: 0.1\n"
    )
    (site / "echo_runner-0.1.dist-info" / "entry_points.txt").write_text(
        "[hillab.runners]\necho = echo_runner:EchoRunner\nmislabelled = echo_runner:Broken\n"
        "missing = no_such_module:Runner\n"
    )
    monkeypatch.syspath_prepend(str(site))
    old = __import__("os").environ.get("PYTHONPATH")
    monkeypatch.setenv("PYTHONPATH", str(site) + (f"{os.pathsep}{old}" if old else ""))
    registry.clear()
    yield site
    sys.modules.pop("echo_runner", None)
    registry.clear()


def add_echo(project: Path, args: str) -> None:
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "tests:\n",
            "tests:\n  - id: echo\n    runner: echo\n"
            f"    args: {args}\n"
            "    variants:\n      host: { provider: native_sim, target: native_sim }\n",
            1,
        )
    )


def test_a_plug_in_runner_is_found_and_broken_ones_left_out(plugin):
    names = registry.names()
    assert "echo" in names and {"hillab", "pytest", "twister"} <= set(names)
    assert "mislabelled" not in names and "missing" not in names


def test_a_plug_in_runner_runs_like_a_built_in(plugin, project, home, fake_lab):
    add_echo(project, '["hello", "!oops"]')
    engine = Engine(home, Config(health=HealthConfig(canary_idle=None)), inventory=fake_lab)
    run = engine.execute(
        engine.prepare(RunRequest(plan_root=project, filters=Filters(tests=["echo"])))
    )
    job = next(j for j in run.jobs if j.key.startswith("test:echo"))
    assert job.status == "failed", (job.reason, job.diagnoses)
    tree = ResultsTree(home.results)
    rec = next(
        tree.read_record(p) for p in tree.records(run.run_id) if f"/{job.job_id}/" in p.as_posix()
    )
    assert [(c.name, c.status) for c in rec.cases[0].children] == [
        ("hello", "passed"),
        ("!oops", "failed"),
    ]


def test_check_reports_a_runner_that_is_not_installed(project):
    from hillab.plan.check import check_plan
    from hillab.plan.loader import load_plan

    add_echo(project, '["x"]')
    registry.clear()
    lp = load_plan(project / "hillab.yaml")
    assert lp.plan is not None
    check_plan(lp)
    errs = [d for d in lp.diagnostics if d.code == "unknown_runner"]
    assert errs and "'echo' is not installed" in errs[0].message
