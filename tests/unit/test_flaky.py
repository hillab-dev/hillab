"""The flaky verdict (decision 0024, section 2): in the job, across runs, by case."""

from __future__ import annotations

from jigworks.plan.models import FlakyWindow
from jigworks.records.flaky import assess
from jigworks.records.models import CaseRecord, TestRecord


def rec(status: str, attempt: int = 1, cases: dict[str, str] | None = None) -> TestRecord:
    return TestRecord(
        test_id="p/suite",
        job_id="j1",
        attempt=attempt,
        run_id="r_now",
        status=status,  # type: ignore[arg-type]
        started_at="2026-12-16T00:00:00Z",
        cases=[
            CaseRecord(
                name="net",
                children=[CaseRecord(name=n, status=s) for n, s in (cases or {}).items()],  # type: ignore[arg-type]
            )
        ]
        if cases
        else [],
    )


KW = {"plan": "p", "test_id": "suite", "repo": None, "commit": "c1", "window": FlakyWindow()}


def test_a_single_decided_attempt_is_not_flaky():
    v = assess(rec("failed"), [], index=None, dirty=False, **KW)
    assert not v.flaky and not v.evidence and not v.retried_pass


def test_broken_neither_counts_nor_is_judged():
    v = assess(rec("passed", 2), [rec("broken")], index=None, dirty=False, **KW)
    assert not v.flaky and not v.retried_pass
    assert not assess(rec("broken", 2), [rec("passed")], index=None, dirty=False, **KW).flaky


def test_a_pass_on_retry_is_flaky_and_a_retried_pass():
    v = assess(rec("passed", 2), [rec("failed")], index=None, dirty=False, **KW)
    assert v.flaky and v.retried_pass and v.evidence == ["attempt 1"]


def test_a_case_that_flipped_between_attempts_is_named():
    first = rec("failed", 1, {"tcp": "failed", "udp": "passed", "dns": "failed"})
    last = rec("failed", 2, {"tcp": "passed", "udp": "passed", "dns": "failed"})
    v = assess(last, [first], index=None, dirty=False, **KW)
    assert v.cases == ["net/tcp"]
    assert not v.flaky  # the test failed both times: the case is flaky, the test's verdict isn't


def test_a_dirty_tree_is_no_evidence_across_runs(tmp_path):
    from jigworks.records.index import Index

    idx = Index(tmp_path / "i.db")
    v = assess(rec("failed"), [], index=idx, dirty=True, **KW)
    assert not v.flaky


def test_a_broken_attempts_cases_are_no_evidence():
    broken = rec("broken", 1, {"tcp": "failed"})
    last = rec("passed", 2, {"tcp": "passed"})
    v = assess(last, [broken], index=None, dirty=False, **KW)
    assert v.cases == [] and not v.flaky
