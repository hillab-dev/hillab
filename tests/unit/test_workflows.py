"""The release gate: nothing is published unless every job of `ci` passed.

release.yml publishes on ci.yml's `verdict`, not on the workflow's result, so a job left out of
the verdict could fail without stopping a release.
"""

from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

WORKFLOWS = Path(__file__).parents[2] / ".github" / "workflows"


def jobs(name: str) -> dict[str, Any]:
    return YAML(typ="safe").load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]


def test_the_verdict_covers_every_ci_job() -> None:
    ci = jobs("ci.yml")
    assert set(ci["verdict"]["needs"]) == set(ci) - {"verdict"}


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
