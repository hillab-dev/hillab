"""The release gate: nothing is published unless every job of `ci` passed.

release.yml publishes on ci.yml's `verdict`, not on the workflow's result, so a job left out of
the verdict could fail without stopping a release.
"""

import re
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

WORKFLOWS = Path(__file__).parents[2] / ".github" / "workflows"


def jobs(name: str) -> dict[str, Any]:
    return YAML(typ="safe").load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]


def test_the_verdict_covers_every_ci_job() -> None:
    ci = jobs("ci.yml")
    assert set(ci["verdict"]["needs"]) == set(ci) - {"verdict", "ci-passed"}


def test_the_required_check_covers_every_suite_a_pull_request_runs() -> None:
    ci = jobs("ci.yml")
    full_only = {name for name, job in ci.items() if job.get("if") == "inputs.full"}
    assert full_only == {"macos", "windows"}
    assert set(ci["ci-passed"]["needs"]) == set(ci) - full_only - {"verdict", "ci-passed"}
    assert ci["ci-passed"]["if"] == "always()"


def test_the_job_that_publishes_to_pypi_pins_its_action_to_a_commit() -> None:
    uses = [step.get("uses", "") for step in jobs("release.yml")["pypi"]["steps"]]
    (publish,) = [u for u in uses if u.startswith("pypa/gh-action-pypi-publish@")]
    assert re.fullmatch(r"[0-9a-f]{40}", publish.partition("@")[2])


def test_a_release_builds_only_on_the_verdict() -> None:
    build = jobs("release.yml")["build"]
    assert build["needs"] == "ci"
    assert "needs.ci.outputs.passed == 'true'" in build["if"]


@pytest.mark.parametrize("job", ["pypi", "image", "github-release"])
def test_each_publish_job_checks_the_ones_before_it(job: str) -> None:
    spec = jobs("release.yml")[job]
    needs = [spec["needs"]] if isinstance(spec["needs"], str) else spec["needs"]
    assert "build" in needs
    for need in needs:
        assert f"needs.{need}.result == 'success'" in spec["if"]
