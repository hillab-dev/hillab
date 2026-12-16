"""Flaky, stored (decision 0024, section 2).

A test is flaky when, on the same history key (plan, test, variant, target, repo), it both
passed and failed on the same commit within the plan's window: the last ``runs`` runs of the
key, none older than ``days``. A pass on a retry within the job is such a pair by itself. Runs
from a working tree with changes (``dirty``) are no evidence: their code isn't the commit's.
``broken`` never counts: that is the lab, not the test.

The engine calls :func:`assess` when a test job ends; gates, the API, the dashboard and the
report read what it stored.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from jigworks.records.models import TestRecord

if TYPE_CHECKING:
    from jigworks.plan.models import FlakyWindow
    from jigworks.records.index import Index
    from jigworks.records.writer import ResultsTree

DECIDED = ("passed", "failed")


def other(status: str) -> str:
    return "failed" if status == "passed" else "passed"


@dataclass
class Verdict:
    flaky: bool = False
    evidence: list[str] = field(default_factory=list)  # run ids, then "attempt N"
    cases: list[str] = field(default_factory=list)  # case paths flaky on the same terms
    retried_pass: bool = False


def window_jobs(
    index: Index,
    *,
    plan: str,
    repo: str | None,
    test_id: str,
    variant: str | None,
    target: str | None,
    window: FlakyWindow,
    run_id: str,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """The key's final jobs in the window, newest first, this run's left out."""
    since = (now or datetime.now(UTC)) - timedelta(days=window.days)
    got = index.history_jobs(
        test_id=test_id,
        plan=plan,
        variant=variant,
        target=target,
        repos=[repo],
        since=since.strftime("%Y-%m-%dT%H:%M:%S"),
        limit=window.runs + 1,
    )
    same = [
        j
        for j in got
        if j["run_id"] != run_id and j["variant"] == variant and j["target"] == target
    ]
    return same[: window.runs]


def _leaves(rec: TestRecord) -> dict[str, str]:
    """A record's decided cases by path."""
    out: dict[str, str] = {}
    for c in rec.cases:
        for path, leaf in c.leaves():
            if leaf.status in DECIDED:
                out[path] = leaf.status
    return out


def _case_statuses(results: ResultsTree, jobs: Sequence[dict[str, Any]]) -> dict[str, set[str]]:
    """Every decided status each case path had in these jobs, over all their attempts. Read
    from the records (the index keeps only cases that didn't pass); the jobs are one commit's
    within the window, so few."""
    seen: dict[str, set[str]] = {}
    for j in jobs:
        attempts = results.job_dir(j["run_id"], j["id"]) / "attempts"
        for path in sorted(attempts.glob("*/record.json")) if attempts.is_dir() else []:
            try:
                rec = results.read_record(path)
            except (OSError, ValueError):
                continue  # a record unreadable now is no evidence
            if rec.status not in DECIDED:
                continue  # broken: the lab's, its cases' results aren't evidence either
            for case, status in _leaves(rec).items():
                seen.setdefault(case, set()).add(status)
    return seen


def assess(
    record: TestRecord,
    earlier: Sequence[TestRecord],
    *,
    index: Index | None,
    results: ResultsTree | None = None,
    plan: str,
    test_id: str,
    repo: str | None,
    commit: str | None,
    dirty: bool,
    window: FlakyWindow,
    now: datetime | None = None,
) -> Verdict:
    """The verdict on a test job's last attempt (``record``), given its earlier attempts in the
    job and the index's history of the key (``test_id``: the plan's id, without the plan)."""
    v = Verdict()
    if record.status not in DECIDED:
        return v
    against = other(record.status)
    # in the job: a pass after a failure, or the reverse, on the same code by construction
    retried = [a for a in earlier if a.status == against]
    v.retried_pass = record.status == "passed" and bool(retried)
    runs: list[str] = []
    jobs: list[dict[str, Any]] = []
    if index is not None and commit is not None and not dirty:
        jobs = [
            j
            for j in window_jobs(
                index,
                plan=plan,
                repo=repo,
                test_id=test_id,
                variant=record.variant,
                target=record.target,
                window=window,
                run_id=record.run_id,
                now=now,
            )
            if j["commit"] == commit and not j.get("dirty")
        ]
        runs = sorted({j["run_id"] for j in jobs if j["status"] == against}, reverse=True)
    v.evidence = runs + [f"attempt {a.attempt}" for a in retried]
    v.flaky = bool(v.evidence)
    # cases: the same rule, path by path, over the same jobs and this job's earlier attempts
    mine = _leaves(record)
    if mine:
        seen = _case_statuses(results, jobs) if results is not None else {}
        for a in earlier:
            if a.status not in DECIDED:
                continue
            for path, status in _leaves(a).items():
                seen.setdefault(path, set()).add(status)
        v.cases = sorted(p for p, s in mine.items() if other(s) in seen.get(p, set()))
    return v
