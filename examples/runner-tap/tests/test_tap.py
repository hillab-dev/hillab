"""The TAP runner: its parser, its verdicts, and its settings through HIL Lab. Run from the
repository's root, with the package installed:

    uv pip install -e examples/runner-tap
    uv run --no-sync pytest examples/runner-tap/tests
"""

from __future__ import annotations

from pathlib import Path

import pytest
from hillab_tap import TapRunner, TapSettings, parse_tap

from hillab.plan import extension_settings
from hillab.records.models import TestRecord
from hillab.runners import registry
from hillab.runners.spec import AttemptSpec
from hillab.sched.attempt import base_record

STREAM = """TAP version 13
1..5
ok 1 - boots
not ok 2 - reads the sensor
  ---
  message: timed out
  ...
ok 3 - erases flash # SKIP no flash on this board
not ok 4 - low-power mode # TODO not written yet
ok 5
"""


def test_parse_reads_the_plan_and_each_result():
    tap = parse_tap(STREAM)
    assert tap.planned == 5 and tap.bailed is None
    assert [(c.name, c.status) for c in tap.cases] == [
        ("boots", "passed"),
        ("reads the sensor", "failed"),
        ("erases flash", "skipped"),
        ("low-power mode", "skipped"),
        ("test 5", "passed"),
    ]
    assert tap.cases[2].message == "no flash on this board"
    assert parse_tap(STREAM, todo="fail").cases[3].status == "failed"


def test_parse_stops_at_bail_out():
    tap = parse_tap("1..3\nok 1 - a\nBail out! board stopped answering\nok 2 - b\n")
    assert tap.bailed == "board stopped answering"
    assert [c.name for c in tap.cases] == ["a"]


def spec(tmp_path: Path, script: str, **settings) -> AttemptSpec:
    (tmp_path / "t.sh").write_text(script, encoding="utf-8")
    return AttemptSpec(
        run_id="r1",
        job_id="j1",
        job_key="test:selftest:host",
        attempt=1,
        attempt_dir=str(tmp_path / "attempt"),
        results_root=str(tmp_path),
        plan_root=str(tmp_path),
        plan_name="p",
        test={"id": "selftest", "runner": "tap", "args": ["sh", "t.sh"]},
        variant="host",
        provider="native_sim",
        timeout_s=10,
        settings=extension_settings.check(TapRunner, settings).as_json(),
    )


def run(s: AttemptSpec) -> TestRecord:
    return TapRunner().run(s, None, base_record(s))


def test_a_failing_case_fails_the_attempt(tmp_path):
    rec = run(spec(tmp_path, f"cat <<'EOF'\n{STREAM}EOF\n"))
    assert rec.status == "failed"
    assert rec.message == "1 of 5 failed: reads the sensor"
    assert [c.name for c in rec.cases[0].children][:2] == ["boots", "reads the sensor"]
    assert (
        (tmp_path / "attempt" / "attachments" / "tap.log")
        .read_text(encoding="utf-8")
        .startswith("$ sh t.sh")
    )


def test_settings_change_what_it_reads_and_how_todo_counts(tmp_path):
    script = 'printf "1..1\\nnot ok 1 - later # TODO\\n" > "$HILLAB_OUT/result.tap"\n'
    assert run(spec(tmp_path, script, file="result.tap")).status == "skipped"
    assert run(spec(tmp_path, script, file="result.tap", todo="fail")).status == "failed"


def test_blame(tmp_path):
    passed_but_exit_1 = run(spec(tmp_path, 'echo "1..1"; echo "ok 1"; exit 1\n'))
    assert passed_but_exit_1.status == "failed"
    assert passed_but_exit_1.diagnoses[0].code == "command_failed"
    short = run(spec(tmp_path, 'echo "1..3"; echo "ok 1"\n'))
    assert short.status == "failed" and short.diagnoses[0].code == "tap_plan"
    silent = run(spec(tmp_path, "echo hello\n"))
    assert silent.status == "broken" and silent.diagnoses[0].kind == "test"


def test_settings_are_checked():
    assert extension_settings.check(TapRunner, {"todo": "fail"}).ok
    bad = extension_settings.check(TapRunner, {"todo": "maybe", "fiel": "x"})
    assert [loc for loc, _ in bad.errors] == [("fiel",), ("todo",)]
    assert TapRunner.Settings is TapSettings


def test_installed_runner_registers_under_its_name():
    registry.clear()
    if registry.get("tap") is None:
        pytest.skip("the package isn't installed (uv pip install -e examples/runner-tap)")
    assert isinstance(registry.get("tap"), TapRunner)
