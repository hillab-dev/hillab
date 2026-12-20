"""A job that never ran still gets a record: the attempt after any that did, never in place of
one, lasting as long as the job waited (issue #63)."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from types import SimpleNamespace

from hillab.plan.compile import Job
from hillab.records.models import DiagnosisRecord, JobSummary, TestRecord
from hillab.sched.engine import Engine
from hillab.sched.runstate import JobState


def _setup():
    written: list[TestRecord] = []
    eng = SimpleNamespace(results=SimpleNamespace(write_record=written.append))
    p = SimpleNamespace(
        plan=SimpleNamespace(name="demo", test_by_id=lambda tid: None),
        run=SimpleNamespace(run_id="r_1"),
    )
    job = Job(key="test:smoke", kind="test", test_id="smoke", timeout_s=60)
    js = JobState(
        job=job,
        job_id="j_1",
        summary=JobSummary(job_id="j_1", key=job.key, kind="test", test_id="smoke"),
    )
    return eng, p, js, written


NO_WORKER = DiagnosisRecord(code="no_worker", kind="station", message="no connected worker")


def test_an_unschedulable_retry_is_the_next_attempt_not_the_first():
    eng, p, js, written = _setup()
    first = TestRecord(
        test_id="demo/smoke",
        job_id="j_1",
        run_id="r_1",
        attempt=1,
        status="broken",
        started_at="2026-12-20T00:00:00Z",
    )
    js.attempts.append(first)
    js.worker_wait_since = time.monotonic() - 600  # waited ten minutes for a worker
    Engine._synthetic_record(eng, p, js, "broken", NO_WORKER, "unschedulable")  # type: ignore[arg-type]
    (rec,) = written
    assert rec.attempt == 2
    assert [a.attempt for a in js.attempts] == [1, 2]
    assert 599_000 <= rec.duration_ms <= 601_000
    started = datetime.strptime(rec.started_at, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    assert abs((datetime.now(UTC) - started).total_seconds() - 600) < 5  # when the wait began


def test_a_job_that_never_waited_is_attempt_one_and_takes_no_time():
    eng, p, js, written = _setup()
    Engine._synthetic_record(eng, p, js, "skipped", None, "dependency failed")  # type: ignore[arg-type]
    (rec,) = written
    assert (rec.attempt, rec.duration_ms) == (1, 0)
