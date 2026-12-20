"""A test that finished but whose process doesn't exit (a sandbox container podman doesn't
remove): the attempt stops waiting, and the test's own verdict stands."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from hillab.records.writer import ResultsTree
from hillab.runners.spec import AttemptSpec
from hillab.sched import executor

# runs the attempt, then hangs on the way out like the stuck sandbox did
HANG_AFTER = "import subprocess, sys, time; subprocess.run(sys.argv[1:]); time.sleep(600)"


def _spec(tmp_path: Path, timeout_s: float) -> AttemptSpec:
    return AttemptSpec(
        run_id="r1",
        job_id="j1",
        job_key="test:smoke:x",
        attempt=1,
        attempt_dir=str(ResultsTree(tmp_path).attempt_dir("r1", "j1", 1)),
        results_root=str(tmp_path),
        plan_root=str(tmp_path),
        plan_name="p",
        test={"id": "smoke", "runner": "hillab", "entry": "tests/smoke.py:test"},
        variant="x",
        provider="no-such-provider",  # records broken at once: a record to finish with
        timeout_s=timeout_s,
    )


def _hang_after(inner: list[str]) -> list[str]:
    return [sys.executable, "-c", HANG_AFTER, sys.executable, *inner[1:]]


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(executor, "TERM_GRACE_S", 1.0)


def test_a_finished_test_that_does_not_exit_is_stopped_and_its_verdict_stands(
    tmp_path, quick, monkeypatch
):
    monkeypatch.setattr(executor, "EXIT_GRACE_S", 1.0)
    seen = []

    def on_stuck(attachments: Path) -> None:
        seen.append(attachments)
        (attachments / "exit-stuck.log").write_text("engine says: still there\n")

    t0 = time.monotonic()
    res = executor.run_attempt(
        _spec(tmp_path, timeout_s=120),
        ResultsTree(tmp_path),
        sandbox=(_hang_after, lambda ledger: None),
        on_stuck=on_stuck,
    )
    assert time.monotonic() - t0 < 60  # not the 120 s timeout
    rec = res.record
    assert rec.status == "broken"  # the test's own verdict, not a timeout's "failed"
    codes = {d.code: d.kind for d in rec.diagnoses}
    assert codes.get("exit_stuck") == "info" and "timeout" not in codes, rec.diagnoses
    assert seen == [ResultsTree(tmp_path).attempt_dir("r1", "j1", 1) / "attachments"]
    assert "attachments/exit-stuck.log" in rec.attachments


def test_a_timeout_after_the_record_is_not_the_tests(tmp_path, quick, monkeypatch):
    """The deadline comes before the grace ends: still stuck on the way out, not a timeout."""
    monkeypatch.setattr(executor, "EXIT_GRACE_S", 300.0)
    rec = executor.run_attempt(
        _spec(tmp_path, timeout_s=8),
        ResultsTree(tmp_path),
        sandbox=(_hang_after, lambda ledger: None),
    ).record
    codes = [d.code for d in rec.diagnoses]
    assert "exit_stuck" in codes and "timeout" not in codes, rec.diagnoses
    assert rec.status == "broken"


def test_a_test_that_never_records_still_times_out(tmp_path, quick, monkeypatch):
    monkeypatch.setattr(executor, "EXIT_GRACE_S", 1.0)

    def hang(inner: list[str]) -> list[str]:
        return [sys.executable, "-c", "import time; time.sleep(600)"]

    rec = executor.run_attempt(
        _spec(tmp_path, timeout_s=2), ResultsTree(tmp_path), sandbox=(hang, lambda ledger: None)
    ).record
    assert rec.status == "broken"
    assert [d.code for d in rec.diagnoses][:1] == ["timeout"], rec.diagnoses


def test_the_sandbox_saves_what_its_engine_says(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from hillab.service.workers.sandbox import OciBackend

    fake = tmp_path / "podman"
    fake.write_text('#!/bin/sh\necho "podman $*"\n')
    fake.chmod(0o755)
    backend = OciBackend.__new__(OciBackend)
    monkeypatch.setattr(backend, "engine", lambda image: SimpleNamespace(cli=str(fake)))
    backend.stuck_evidence("hl-sandbox-x", tmp_path / "att")
    log = (tmp_path / "att" / "exit-stuck.log").read_text()
    assert "sandbox hl-sandbox-x wrote its record but hadn't exited" in log
    assert "podman inspect --format {{json .State}} hl-sandbox-x" in log
    assert "podman top hl-sandbox-x" in log and "podman ps -a" in log
