"""``hil check`` says when a push won't run the plan (#234)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hillab.cli import app

PLAN = """\
schema_version: "1"
name: demo
builds:
  - id: app
    system: command
    command: "true"
    targets: [native_sim]
tests:
  - id: smoke
    build: app
    runner: command
    args: ["true"]
    variants:
      sim: { provider: native_sim }
"""


def check(tmp_path: Path, plan: str, *args: str):
    (tmp_path / "hillab.yaml").write_text(plan, encoding="utf-8")
    home = str(tmp_path / "home")
    return CliRunner().invoke(app, ["check", str(tmp_path), "--home", home, *args])


@pytest.mark.parametrize("events", ["", "events:\n  manual: {}\n"])
@pytest.mark.parametrize("args", [(), ("--event", "push")])
def test_a_plan_without_push_gets_a_note(tmp_path: Path, events: str, args: tuple[str, ...]):
    result = check(tmp_path, PLAN + events, *args)
    assert result.exit_code == 0, result.output
    assert "note: no events.push" in result.output and "[no_push_event]" in result.output
    assert "plan ok" in result.output


def test_a_note_is_not_a_warning(tmp_path: Path):
    found = json.loads(check(tmp_path, PLAN, "--json").stdout)
    text = json.dumps(found)
    assert found["ok"] is True
    assert '"severity": "note"' in text and "no_push_event" in text
    with_push = check(tmp_path, PLAN + "events:\n  push: {}\n")
    without = check(tmp_path, PLAN)
    count = lambda r: r.output.split("plan ok ")[1]  # noqa: E731
    assert count(with_push) == count(without)


@pytest.mark.parametrize(
    ("events", "args"), [("events:\n  push: {}\n", ()), ("", ("--event", "manual"))]
)
def test_no_note_with_push_or_about_another_event(
    tmp_path: Path, events: str, args: tuple[str, ...]
):
    result = check(tmp_path, PLAN + events, *args)
    assert "plan ok" in result.output and "no_push_event" not in result.output
