"""A skipped or unschedulable job's record (``Engine._synthetic_record``) comes after the
attempts that ran, so it never replaces one (found in a drill: a retry that found no worker
overwrote the first attempt's ``agent_error`` record, and history showed one try)."""

from __future__ import annotations

from types import SimpleNamespace

from hillab.records.models import DiagnosisRecord, TestRecord
from hillab.records.writer import ResultsTree
from hillab.sched.engine import Engine


def _job(attempts: list[TestRecord]) -> SimpleNamespace:
    job = SimpleNamespace(
        test_id="slow", variant="host", provider="native_sim", runner="command", target="native_sim"
    )
    return SimpleNamespace(job_id="j1", job=job, attempts=attempts)


def _engine(tmp_path) -> tuple[SimpleNamespace, SimpleNamespace]:
    eng = SimpleNamespace(results=ResultsTree(tmp_path / "results"))
    p = SimpleNamespace(
        plan=SimpleNamespace(name="demo", test_by_id=lambda _id: None),
        run=SimpleNamespace(run_id="r1"),
    )
    return eng, p


def test_an_unschedulable_retry_is_written_after_the_attempt_that_ran(tmp_path):
    eng, p = _engine(tmp_path)
    first = TestRecord(
        test_id="demo/slow",
        job_id="j1",
        attempt=1,
        run_id="r1",
        status="broken",
        started_at="2026-12-20T22:04:41Z",
        diagnoses=[DiagnosisRecord(code="agent_error", kind="station", message="unreachable")],
    )
    eng.results.write_record(first)
    js = _job([first])
    no_worker = DiagnosisRecord(code="no_worker", kind="station", message="no connected worker")
    Engine._synthetic_record(eng, p, js, "broken", no_worker, "unschedulable")  # type: ignore[arg-type]

    assert [r.attempt for r in js.attempts] == [1, 2]
    on_disk = sorted(
        (eng.results.read_record(path) for path in eng.results.records("r1")),
        key=lambda r: r.attempt,
    )
    assert [(r.attempt, [d.code for d in r.diagnoses]) for r in on_disk] == [
        (1, ["agent_error"]),
        (2, ["no_worker"]),
    ]


def test_a_job_that_never_ran_is_attempt_one(tmp_path):
    eng, p = _engine(tmp_path)
    js = _job([])
    Engine._synthetic_record(eng, p, js, "skipped", None, "needs failed")  # type: ignore[arg-type]
    assert [r.attempt for r in js.attempts] == [1]
