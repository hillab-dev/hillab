"""Records written straight to a home's results tree and its index, as a lab writes them, with
no engine and no lab: what the report's synthetic homes (``report_lab``, ``report_home``,
``report_suite``) share."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from hillab.home import Home
from hillab.records.index import Index
from hillab.records.models import JobSummary, RunRecord, TestRecord
from hillab.records.writer import ResultsTree


def iso(t: datetime) -> str:
    """A record's timestamp: UTC, milliseconds, ``Z``."""
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def summary(
    rec: TestRecord, *, test_id: str, key: str, variant_kind: str, **more: Any
) -> JobSummary:
    """The run's summary of the job whose final attempt is ``rec``."""
    return JobSummary(
        job_id=rec.job_id,
        key=key,
        kind="test",
        test_id=test_id,
        variant=rec.variant,
        variant_kind=variant_kind,
        target=rec.target,
        station_id=rec.station_id,
        status=rec.status,
        attempts=rec.attempt,
        **more,
    )


class Records:
    """A home's results tree and index, written together."""

    def __init__(self, home: Home, index: Index):
        self.tree = ResultsTree(home.results)
        self.index = index

    def record(self, rec: TestRecord) -> None:
        self.tree.write_record(rec)
        self.index.ingest_record(rec)

    def run(self, run: RunRecord) -> None:
        self.tree.write_run(run)
        self.index.upsert_run(run)
