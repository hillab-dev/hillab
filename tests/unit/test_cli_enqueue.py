"""``jigworks enqueue``: a repo, or a plan directory on this host (``--plan-root``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import jigworks.sched.client as client_mod
from jigworks.cli import app as cli_app
from jigworks.home import Home


@pytest.fixture
def submitted(monkeypatch) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []
    monkeypatch.setattr(client_mod.DaemonClient, "alive", lambda self: True)
    monkeypatch.setattr(
        client_mod.DaemonClient, "submit", lambda self, body: got.append(body) or "r_1"
    )
    return got


def test_a_plan_root_goes_as_plan_root_with_its_filters(tmp_path: Path, submitted):
    home = Home.resolve(tmp_path / "home").ensure()
    plan = tmp_path / "plan"
    plan.mkdir()
    r = CliRunner().invoke(
        cli_app,
        [
            *("enqueue", "--plan-root", str(plan), "--only", "hardware"),
            *("--priority", "nightly", "--json", "--home", str(home.root)),
        ],
    )
    assert r.exit_code == 0, r.output
    [body] = submitted
    assert body["plan_root"] == str(plan.resolve())
    assert body["filters"] == {"kinds": ["hardware"]}
    assert body["priority"] == "nightly"
    assert "repo" not in body and "ref" not in body


def test_a_repo_goes_as_before(tmp_path: Path, submitted):
    home = Home.resolve(tmp_path / "home").ensure()
    url = "https://example.com/x.git"
    r = CliRunner().invoke(cli_app, ["enqueue", url, "main", "--home", str(home.root)])
    assert r.exit_code == 0, r.output
    assert submitted == [
        {"event": "manual", "trigger": "manual", "priority": "pr", "repo": url, "ref": "main"}
    ]


@pytest.mark.parametrize("args", [[], ["https://example.com/x.git", "--plan-root", "."]])
def test_one_of_a_repo_or_a_plan_root(tmp_path: Path, submitted, args):
    home = Home.resolve(tmp_path / "home").ensure()
    r = CliRunner().invoke(cli_app, ["enqueue", *args, "--home", str(home.root)])
    assert r.exit_code == 2
    assert not submitted


def test_run_exits_as_documented_whether_it_ran_here_or_on_the_daemon():
    """README: 0 passed, 1 failed, 3 incomplete, 2 a run that never started (a daemon's run of a
    bad plan ends `error`, as a local one exits 2)."""
    from jigworks.cli.run import _exit_code

    assert [_exit_code(o) for o in ("passed", "failed", "incomplete", "error")] == [0, 1, 3, 2]
