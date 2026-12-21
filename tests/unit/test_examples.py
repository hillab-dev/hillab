"""Every example in ``examples/`` stays valid: each plan passes ``hillab check``, and each CI
file is YAML with the command the docs say it runs."""

from __future__ import annotations

from pathlib import Path

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

from hillab.cli import app

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
_YAML = YAML(typ="safe")
PLANS = sorted(EXAMPLES.glob("*/hillab.yaml"))
CI = sorted((EXAMPLES / "ci").glob("*.yml"))


def test_there_are_examples():
    assert PLANS and CI


@pytest.mark.parametrize("plan", PLANS, ids=lambda p: p.parent.name)
def test_each_example_plan_passes_check(plan: Path, tmp_path: Path):
    result = CliRunner().invoke(app, ["check", str(plan.parent), "--home", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "plan ok" in result.output


@pytest.mark.parametrize("ci", CI, ids=lambda p: p.name)
def test_each_ci_example_is_yaml_that_submits(ci: Path):
    doc = _YAML.load(ci.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    text = ci.read_text(encoding="utf-8")
    assert "hillab submit" in text or "hillab@" in text
    assert "HILLAB_TOKEN" in text and "HILLAB_URL" in text


def test_the_gitlab_example_sends_gitlabs_own_variables():
    job = _YAML.load((EXAMPLES / "ci" / "gitlab-ci.yml").read_text(encoding="utf-8"))["hil"]
    (line,) = job["script"]
    for var in ("$CI_PROJECT_URL", "$CI_COMMIT_BRANCH", "$CI_COMMIT_SHA"):
        assert var in line
    assert job["variables"]["GIT_STRATEGY"] == "none"
    assert job["artifacts"]["reports"]["junit"] == "results/hil.xml"
