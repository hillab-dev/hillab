"""A suite's runs written straight to a home's results tree and index, for the report's case
pages and inline evidence: pytest-shaped (a phase per test, a stamped console log) or
Twister-shaped (cases only, an unstamped runner log)."""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from hillab.home import Config, Home, RepoConfig
from hillab.records.index import Index
from hillab.records.models import CaseRecord, JobSummary, PhaseRecord, RunRecord, TestRecord
from hillab.records.writer import ResultsTree

REPO = "https://example.com/acme/demo.git"
CONFIG = Config(repos=[RepoConfig(url=REPO)])
T0 = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
# a 1x1 PNG
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def tree(leaves: dict[str, tuple[str, int, str | None]]) -> list[CaseRecord]:
    root: dict[str, Any] = {}
    for path, (status, ms, msg) in leaves.items():
        node = root
        *groups, leaf = path.split("/")
        for g in groups:
            node = node.setdefault(g, {})
        node[leaf] = CaseRecord(name=leaf, status=status, duration_ms=ms, message=msg)  # type: ignore[arg-type]

    def build(name: str, v: Any) -> CaseRecord:
        if isinstance(v, CaseRecord):
            return v
        return CaseRecord(name=name, children=[build(k, x) for k, x in v.items()])

    return [build(k, v) for k, v in root.items()]


class Suite:
    """Runs of one test, ``suite`` in plan ``demo`` (variant ``hw``, target ``board``)."""

    def __init__(self, home: Home, index: Index, test: str = "suite"):
        self.home, self.idx, self.test = home, index, test
        self.tree = ResultsTree(home.results)
        self.n = 0

    def run(
        self,
        leaves: dict[str, tuple[str, int, str | None]],
        *,
        shape: str = "pytest",
        status: str | None = None,
        extra_log: list[str] | None = None,
        files: dict[str, bytes] | None = None,
        flaky_cases: list[str] | None = None,
        case_files: dict[str, list[str]] | None = None,
    ) -> str:
        """One run, one attempt. ``pytest``: a phase per ``file/test`` and a console log with a
        start and end line per case; ``twister``: no phases, ``twister.log`` unstamped.
        ``files``: more attachments by name under ``attachments/``; ``case_files``: those a
        case names (its leaf's attachments)."""
        self.n += 1
        run_id, job_id = f"01RUN{self.n:05d}", f"j{self.n:05d}"
        start = T0 + timedelta(hours=self.n)
        status = status or (
            "failed" if any(v[0] == "failed" for v in leaves.values()) else "passed"
        )
        adir = self.tree.attempt_dir(run_id, job_id, 1)
        att = adir / "attachments"
        att.mkdir(parents=True, exist_ok=True)
        phases: list[PhaseRecord] = []
        lines: list[str] = []
        t = start
        for path, (st, ms, msg) in leaves.items():
            file, _, rest = path.partition("/")
            if shape == "pytest":
                phases.append(
                    PhaseRecord(
                        name=f"{file}::{rest}",
                        started_at=iso(t),
                        duration_ms=ms,
                        result="fail" if st == "failed" else "continue",
                        message=msg,
                    )
                )
                lines.append(f"[{iso(t)}] >> {rest} starts")
                if msg:
                    lines.append(f"[{iso(t + timedelta(milliseconds=ms // 2))}] !! {msg}")
                lines.append(f"[{iso(t + timedelta(milliseconds=ms))}] << {rest} {st}")
            else:
                lines.append(f"INFO - {rest} {st.upper()}")
            t += timedelta(milliseconds=ms + 5)
        lines += extra_log or []
        names = []
        log = "console-dut.log" if shape == "pytest" else "twister.log"
        (att / log).write_text("\n".join(lines) + "\n", encoding="utf-8")
        names.append(f"attachments/{log}")
        for name, data in (files or {}).items():
            (att / name).parent.mkdir(parents=True, exist_ok=True)
            (att / name).write_bytes(data)
            names.append(f"attachments/{name}")
        cases = tree(leaves)
        for c in cases:
            for path, leaf in c.leaves():
                leaf.attachments = [f"attachments/{n}" for n in (case_files or {}).get(path, [])]
        rec = TestRecord(
            test_id=f"demo/{self.test}",
            job_id=job_id,
            attempt=1,
            run_id=run_id,
            status=status,  # type: ignore[arg-type]
            started_at=iso(start),
            duration_ms=int((t - start).total_seconds() * 1000),
            variant="hw",
            target="board",
            station_id="lab/a",
            runner="pytest" if shape == "pytest" else "twister",
            phases=phases,
            cases=cases,
            attachments=sorted(names),
        )
        self.tree.write_record(rec)
        self.idx.ingest_record(rec)
        run = RunRecord(
            run_id=run_id,
            project="demo",
            repo=REPO,
            event="push",
            ref="main",
            outcome=status,  # type: ignore[arg-type]
            commit=hashlib.sha1(f"{self.test}{self.n}".encode()).hexdigest(),
            started_at=iso(start),
            jobs=[
                JobSummary(
                    job_id=job_id,
                    key=f"test:{self.test}:hw",
                    kind="test",
                    test_id=self.test,
                    variant="hw",
                    variant_kind="hardware",
                    target="board",
                    station_id="lab/a",
                    status=status,  # type: ignore[arg-type]
                    attempts=1,
                    flaky=bool(flaky_cases),
                    flaky_cases=flaky_cases or [],
                )
            ],
        )
        self.tree.write_run(run)
        self.idx.upsert_run(run)
        return run_id
