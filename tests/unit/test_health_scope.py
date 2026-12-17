"""Health by scope (decision 0024, section 4): board and bench faults count against the station,
link faults against the agent; the audit's two-jobs-on-a-dropped-link scenario (audit 6.1)."""

from __future__ import annotations

from jigworks.records.models import DiagnosisRecord, TestRecord, scope_of
from jigworks.sched.stations import StationBook


def record(code: str | None, job: str = "j1") -> TestRecord:
    diags = [DiagnosisRecord(code=code, kind="station")] if code else []
    return TestRecord(
        test_id="p/t",
        job_id=job,
        run_id="r1",
        status="broken" if code else "passed",
        started_at="2026-12-16T00:00:00Z",
        diagnoses=diags,
    )


def book(fake_lab, tmp_path, **kw) -> StationBook:
    b = StationBook(fake_lab, tmp_path / "locks", quarantine_min_jobs=2, **kw)
    return b


def finish(b: StationBook, sid: str, rec: TestRecord) -> str:
    b.info[sid].state = "leased"
    return b.report_job(sid, rec, True)


def test_scopes_come_from_the_code_and_old_records_get_theirs():
    assert scope_of("agent_unreachable") == "link"
    assert scope_of("flash_failed") == "board"
    assert scope_of("port_not_enumerating") == "bench"
    assert scope_of("some_drivers_own_code") == "bench"
    # a v1 record's diagnosis has no scope: it gets its code's (decision 0024, section 5)
    old = DiagnosisRecord.model_validate({"code": "agent_unreachable", "kind": "station"})
    assert old.scope == "link"
    assert DiagnosisRecord(code="assertion_failed", kind="code").scope is None
    given = DiagnosisRecord(code="weird", kind="station", scope="board")
    assert given.scope == "board"


def test_two_jobs_on_a_dropped_link_leave_the_board_healthy(fake_lab, tmp_path):
    """Audit 6.1: before, two in-flight agent_unreachable jobs took the EWMA past 0.5 and
    quarantined a healthy board. A link fault is the agent's: the health doesn't move, and the
    station waits as suspect for its canary, never quarantined."""
    b = book(fake_lab, tmp_path)
    sid = "fake-bench/nrf-a"
    for job in ("j1", "j2"):
        state = finish(b, sid, record("agent_unreachable", job))
        assert state == "suspect"
        b.info[sid].state = "ready"  # its canary passed once the agent was back
    assert b.info[sid].health == 0.0
    assert b.info[sid].state == "ready"


def test_board_and_bench_faults_still_count(fake_lab, tmp_path):
    b = book(fake_lab, tmp_path)
    sid = "fake-bench/nrf-a"
    finish(b, sid, record("port_not_enumerating", "j1"))  # bench
    b.info[sid].state = "ready"
    assert b.info[sid].health > 0.0
    finish(b, sid, record("flash_failed", "j2"))  # board
    b.info[sid].state = "ready"
    finish(b, sid, record("flash_failed", "j3"))
    assert b.info[sid].state == "quarantined"


def test_a_clean_job_still_heals_the_station(fake_lab, tmp_path):
    b = book(fake_lab, tmp_path)
    sid = "fake-bench/nrf-a"
    finish(b, sid, record("flash_failed", "j1"))
    before = b.info[sid].health
    b.info[sid].state = "ready"
    finish(b, sid, record(None, "j2"))
    assert b.info[sid].health < before


def test_a_worker_that_failed_its_job_leaves_the_board_healthy(fake_lab, tmp_path):
    """A worker that couldn't take a test (its images didn't arrive, say) broke the attempt,
    not the board it leased: three in a row quarantined a healthy ESP32-C3 (bench, M6)."""
    from types import SimpleNamespace

    from jigworks.sched.builds import worker_broken

    p = SimpleNamespace(run=SimpleNamespace(run_id="r1"))
    b = book(fake_lab, tmp_path)
    sid = "fake-bench/nrf-a"
    for job in ("j1", "j2", "j3"):
        js = SimpleNamespace(job_id=job, job=SimpleNamespace(target="t"))
        rec = worker_broken(None, p, js, "test", "p/t", 1, "worker w: can't send the images")  # type: ignore[arg-type]
        assert [(d.code, d.kind, d.scope) for d in rec.diagnoses] == [
            ("agent_error", "station", "link")
        ]
        finish(b, sid, rec)
        b.info[sid].state = "ready"
    assert b.info[sid].health == 0.0


def test_a_requalified_station_starts_over(fake_lab, tmp_path):
    """Requalified (every canary cycle passed) is a fresh verdict: one fault after it doesn't
    quarantine the board again on the rate from before (bench, M6)."""
    b = book(fake_lab, tmp_path)
    sid = "fake-bench/nrf-a"
    for job in ("j1", "j2", "j3"):
        finish(b, sid, record("device_gone", job))
    assert b.info[sid].state == "quarantined" and b.info[sid].health > 0.5
    b.set_state(sid, "requalify_pass", "3 canary cycles passed")
    assert (b.info[sid].state, b.info[sid].health) == ("ready", 0.0)
    assert finish(b, sid, record("device_gone", "j4")) == "suspect"  # not quarantined again
