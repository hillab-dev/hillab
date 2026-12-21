"""Results from outside HIL Lab: JUnit XML into a run (``hillab import junit``).

A team with its own CI matrix runs its tests there and imports each job's JUnit file. Each
top-level ``<testsuite>`` becomes a job of the run (its test id from the suite's name, under the
given plan, on the given target and variant) and each ``<testcase>`` a case. ``<failure>`` is
``failed``, ``<skipped>`` is ``skipped`` and ``<error>`` is ``broken`` with the diagnosis
``imported_error`` (kind ``test``): only as good as the framework's own split between the two.

Jobs that share a run key import into one run; the run's gate is judged when it is closed
(``--close``, or by the coordinator once no file has come for ``imports.close_after``). Imported
runs have ``trigger: import``, no station and no retries, and never count toward a station's or
equipment's health. History and flaky detection (same commit, case by case) treat their jobs as
any other run's. The request's ``known_issues`` (a plan's, sent by the CI job) mute each job's
failure as they would a native job's, decided when the job is imported.

The caller holds the home's writer: the daemon's lock for imports, or ``WriterLock`` without a
daemon. Reading the files (:func:`read_files`) happens where they are, in the CI job.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from hillab.plan.models import KnownIssue
from hillab.records.models import (
    CaseRecord,
    DiagnosisRecord,
    ImportRecord,
    JobSummary,
    RunRecord,
    TestRecord,
)
from hillab.records.writer import ResultsTree
from hillab.util.ci import MAX_LENGTH as CI_URL_MAX
from hillab.util.ci import check_ci_url
from hillab.util.fs import atomic_write_bytes, atomic_write_text
from hillab.util.ids import new_id
from hillab.util.timefmt import iso

if TYPE_CHECKING:  # pragma: no cover
    from hillab.records.index import Index

log = logging.getLogger("hillab.import")

IMPORT_ERROR = "imported_error"  # an <error>: the framework's, so the test's (kind test)
DEFAULT_VARIANT = "ci"
VARIANT_KIND = "imported"  # where the job ran, as a run page shows it: not on a station
FILE_MAX = 4 << 20  # one attachment; a bigger one is left out, with a warning
OUTPUT_MAX = 1 << 20  # a suite's or case's system-out or system-err: its last MiB is kept
SUITE_FILES_MAX = 12 << 20  # all of one suite's files together
DIAGNOSES_MAX = 50  # imported_error diagnoses per job; the rest are counted in the last one
KNOWN_ISSUES_MAX = 200  # known_issues: entries one request may carry

IDENT = r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"
Ident = Annotated[str, StringConstraints(pattern=IDENT, max_length=64)]
FileName = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", max_length=128)
]
Text = Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f]*$", max_length=256)]
COMMIT = r"^[0-9a-fA-F]{7,64}$"
REF = r"^[A-Za-z0-9_][A-Za-z0-9_./+@-]{0,254}$"
RUN_ID = r"^r_[0-9A-Za-z]{10,40}$"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImportRefused(Exception):
    """Refused, with the HTTP status that says why: 400 a bad request, 404 no such run, 409
    the run is closed or already has the job."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class ImportedFile(_Model):
    """A file the suite came with: its output, or a file a case named (base64, as JSON
    carries it)."""

    name: FileName
    data: str
    case: str | None = None  # the case's path; None: the suite's own

    @field_validator("data")
    @classmethod
    def _base64(cls, v: str) -> str:
        try:
            base64.b64decode(v, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("data must be base64") from None
        return v

    @classmethod
    def of(cls, name: str, content: bytes, case: str | None) -> ImportedFile:
        return cls(name=name, data=base64.b64encode(content).decode("ascii"), case=case)

    def content(self) -> bytes:
        return base64.b64decode(self.data)


class ImportedSuite(_Model):
    name: Annotated[str, StringConstraints(min_length=1, max_length=256)]
    cases: list[CaseRecord] = Field(default_factory=list)
    started_at: str | None = None
    duration_ms: int = Field(0, ge=0)
    files: list[ImportedFile] = Field(default_factory=list)


class ImportRequest(_Model):
    """One CI job's results for a run, or only ``close`` for the run its key names."""

    @field_validator("ci_url")
    @classmethod
    def _ci_url(cls, v: str | None) -> str | None:
        return None if v is None else check_ci_url(v)

    plan: Ident = Field(description="The plan name the results go under (the run's project)")
    target: Text | None = Field(None, description="The board or target; needed with suites")
    variant: Ident = Field(DEFAULT_VARIANT, description="The variant name")
    test: Ident | None = Field(None, description="Every suite's test id; default: its name")
    labels: dict[Ident, Text] = Field(default_factory=dict, description="Labels for every job")
    run_key: Text | None = Field(
        None, description="Import into the open run with this key (made if there is none)"
    )
    run_id: Annotated[str, StringConstraints(pattern=RUN_ID)] | None = Field(
        None, description="Import into this open run"
    )
    repo: Annotated[str, StringConstraints(max_length=512)] | None = Field(
        None, description="Repo URL; required over TCP"
    )
    ref: Annotated[str, StringConstraints(pattern=REF)] | None = Field(
        None, description="Branch or tag, e.g. refs/heads/main"
    )
    commit: Annotated[str, StringConstraints(pattern=COMMIT)] | None = Field(
        None, description="Commit SHA"
    )
    event: Ident | None = Field(None, description="push, pr or manual; default: from the ref")
    ci_url: str | None = Field(
        None,
        max_length=CI_URL_MAX,
        description="The CI job the results came from, an http(s) URL; the run links back to it",
    )
    source: Text | None = Field(None, description="The JUnit file's name")
    suites: list[ImportedSuite] = Field(
        default_factory=list, description="The top-level test suites, each a job"
    )
    close: bool = Field(False, description="Close the run and judge its gate afterwards")
    known_issues: list[KnownIssue] = Field(
        default_factory=list,
        max_length=KNOWN_ISSUES_MAX,
        description="Mutes, as a plan's known_issues: a failed job that one matches is "
        "recorded failed and muted, and the run's gate counts it neither way",
    )


@dataclass
class ImportResult:
    run: RunRecord
    created: bool
    jobs: list[str] = field(default_factory=list)  # the job ids this import added
    closed: bool = False

    def json(self) -> dict[str, Any]:
        """What the API answers and ``--json`` shows: the run, and the jobs this import added."""
        mine = set(self.jobs)
        return {
            "run_id": self.run.run_id,
            "created": self.created,
            "closed": self.closed,
            "outcome": self.run.outcome,
            "jobs": [
                {
                    "job_id": j.job_id,
                    "key": j.key,
                    "status": j.status,
                    "flaky": j.flaky,
                    "muted": j.muted,
                }
                for j in self.run.jobs
                if j.job_id in mine
            ],
            "gates": [g.model_dump() for g in self.run.gates],
        }


def suite_test_id(name: str) -> str:
    """A suite's name as a test id: what plans allow (letters, digits, ``_.-``, 64 at most)."""
    out = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-.") or "suite"
    if not out[0].isalnum():
        out = "s" + out
    return out[:64]


def event_of(ref: str | None) -> str:
    """The event an imported run gets from its ref: a pull or merge request's is ``pr``, a
    branch's or tag's ``push``, none ``manual``."""
    if not ref:
        return "manual"
    if ref.startswith(("refs/pull/", "refs/merge-requests/")):
        return "pr"
    return "push"


# ------------------------------------------------------------------ reading files (the CI side)
def _safe_name(name: str) -> str:
    out = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._") or "file"
    return out[-120:] if len(out) > 120 else out


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


class _Files:
    """One suite's files, named uniquely, within its budget."""

    def __init__(self, where: str, warnings: list[str]):
        self.where = where
        self.warnings = warnings
        self.files: list[ImportedFile] = []
        self.used: set[str] = set()
        self.budget = SUITE_FILES_MAX

    def add(self, name: str, data: bytes, case: str | None) -> None:
        if len(data) > self.budget:
            self.warnings.append(f"{self.where}: left out {name}: over 12 MiB of files in all")
            return
        base = unique = _safe_name(name)
        n = 1
        while unique in self.used:
            n += 1
            stem, dot, ext = base.partition(".")
            unique = f"{stem}-{n}{dot}{ext}"
        self.used.add(unique)
        self.budget -= len(data)
        self.files.append(ImportedFile.of(unique, data, case))


def read_files(
    paths: list[Path], root: Path
) -> tuple[list[tuple[str, list[ImportedSuite]]], list[str]]:
    """Each JUnit file's suites, with their output and the files their cases name, read
    where the CI job runs: ``[(file name, suites)]`` and warnings. A named file is looked for
    next to the XML file, then under ``root``; one outside ``root`` (the import's directory)
    is refused. ``ValueError``: a file isn't JUnit XML."""
    from hillab.runners.caseutil import read_junit

    root = root.resolve()
    out: list[tuple[str, list[ImportedSuite]]] = []
    warnings: list[str] = []
    for path in paths:
        try:
            suites = read_junit(path, error_status="broken")
        except (OSError, ValueError) as e:
            raise ValueError(f"{path}: {e}") from None
        got: list[ImportedSuite] = []
        for s in suites:
            files = _Files(f"{path.name}: {s.name}", warnings)
            for o in s.outputs:
                stem = "suite" if o.case is None else _safe_name(o.case.replace("/", "."))
                for kind, text in (("system-out", o.stdout), ("system-err", o.stderr)):
                    if not text.strip():
                        continue
                    data = text.encode("utf-8", errors="replace")
                    if len(data) > OUTPUT_MAX:
                        data = b"[earlier output left out]\n" + data[-OUTPUT_MAX:]
                    files.add(f"{stem}.{kind}.txt", data, o.case)
                for named in o.files:
                    found = _named_file(named, path.parent, root)
                    if isinstance(found, str):
                        warnings.append(f"{path.name}: {named}: {found}")
                    elif found.stat().st_size > FILE_MAX:
                        warnings.append(f"{path.name}: left out {named}: over 4 MiB")
                    else:
                        files.add(found.name, found.read_bytes(), o.case)
            got.append(
                ImportedSuite(
                    name=s.name,
                    cases=s.cases,
                    started_at=s.timestamp,
                    duration_ms=s.duration_ms,
                    files=files.files,
                )
            )
        out.append((path.name, got))
    return out, warnings


def _named_file(named: str, here: Path, root: Path) -> Path | str:
    """The file a case named, or why not: missing, or outside the import's directory."""
    p = Path(named)
    candidates = [p] if p.is_absolute() else [here / p, root / p]
    for c in candidates:
        try:
            resolved = c.resolve()
        except (OSError, RuntimeError):
            continue
        if not _within(resolved, root):
            return f"refused: outside {root}"
        if resolved.is_file():
            return resolved
    return "not found"


# ------------------------------------------------------------------ the run (the home's writer)
def _repo(url: str | None) -> str:
    from hillab.util.urls import norm_url

    return norm_url(url) if url else ""


def _key_path(tree: ResultsTree, plan: str, repo: str | None, key: str) -> Path:
    """Where a run key's run id is kept: one file per repo, plan and key."""
    digest = hashlib.sha256(f"{_repo(repo)}\0{plan}\0{key}".encode()).hexdigest()[:32]
    return tree.root / "imports" / f"{digest}.json"


def run_for_key(tree: ResultsTree, plan: str, repo: str | None, key: str) -> str | None:
    try:
        data = json.loads(_key_path(tree, plan, repo, key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("run_id") if data.get("key") == key else None


def _open_run(tree: ResultsTree, req: ImportRequest) -> RunRecord | None:
    """The run the request names, by id or key; None: a new one. Refused when it isn't an
    imported run of this plan, or the commit differs."""
    run_id = req.run_id
    if run_id is None and req.run_key is not None:
        run_id = run_for_key(tree, req.plan, req.repo, req.run_key)
        if run_id is None:
            if not req.suites:
                raise ImportRefused(f"no run has the key {req.run_key!r} in {req.plan}", 404)
            return None
    if run_id is None:
        return None
    try:
        run = tree.read_run(run_id)
    except (FileNotFoundError, ValueError):
        raise ImportRefused(f"no run {run_id}", 404) from None
    if run.trigger != "import" or run.project != req.plan or _repo(run.repo) != _repo(req.repo):
        raise ImportRefused(
            f"run {run_id} isn't an imported run of {req.plan} in {req.repo or 'no repo'}", 409
        )
    if req.commit and run.commit and req.commit != run.commit:
        raise ImportRefused(
            f"run {run_id} is of commit {run.commit[:10]}, not {req.commit[:10]}: "
            "a run is one commit, so give this one another run key",
            409,
        )
    return run


def apply_import(
    tree: ResultsTree,
    index: Index | None,
    req: ImportRequest,
    *,
    requested_by: str | None = None,
    now: datetime | None = None,
) -> ImportResult:
    """Add the request's suites to its run (made if new) and close it if asked. Refused
    (``ImportRefused``) before anything is written."""
    when = iso(now)
    run = _open_run(tree, req)
    if not req.suites:
        if run is None:
            raise ImportRefused("nothing to import: give a JUnit file, or --close with --run-key")
        if not req.close:
            raise ImportRefused("nothing to import: give a JUnit file")
    if req.suites and not req.target:
        raise ImportRefused("give the target the results are for (--target)")
    if run is not None and run.outcome != "running" and req.suites:
        raise ImportRefused(
            f"run {run.run_id} is closed ({run.outcome}): import into a new run "
            "with another run key",
            409,
        )
    # each test id's suites; two of one id in a file share its job, a group each
    by_test: dict[str, list[ImportedSuite]] = {}
    for s in req.suites:
        by_test.setdefault(req.test or suite_test_id(s.name), []).append(s)
    # as a plan's job keys (plan/compile.py's job_key)
    keys = {t: ":".join(["test", t, req.variant, req.target or ""]) for t in by_test}
    have = {j.key for j in run.jobs} if run is not None else set()
    again = sorted(k for k in keys.values() if k in have)
    if again:
        raise ImportRefused(
            f"run {run.run_id if run else ''} already has {', '.join(again)}: a run takes each "
            "test, variant and target once (another target, or another run key)",
            409,
        )
    created = run is None
    if run is None:
        run = RunRecord(
            run_id=new_id("run"),
            project=req.plan,
            repo=req.repo,
            commit=req.commit,
            ref=req.ref,
            event=req.event or event_of(req.ref),
            trigger="import",
            requested_by=requested_by,
            priority="background",
            outcome="running",
            started_at=when,
            imported=ImportRecord(key=req.run_key),
            ci_url=req.ci_url,
        )
    result = ImportResult(run=run, created=created)
    if req.suites:
        for test, suites in by_test.items():
            summary = _add_job(tree, index, run, req, test, keys[test], suites, when)
            run.jobs.append(summary)
            result.jobs.append(summary.job_id)
        assert run.imported is not None
        run.imported.files.append(req.source or "junit.xml")
        run.imported.last_at = when
        tree.write_run(run)
        if created and req.run_key is not None:
            atomic_write_text(
                _key_path(tree, req.plan, req.repo, req.run_key),
                json.dumps({"key": req.run_key, "run_id": run.run_id}) + "\n",
            )
        if index is not None:
            index.upsert_run(run)
    if req.close and run.outcome == "running":
        close_import(tree, index, run, now=now)
        result.closed = True
    return result


def _leaf_files(cases: list[CaseRecord]) -> dict[str, CaseRecord]:
    return {path: leaf for c in cases for path, leaf in c.leaves()}


def _add_job(
    tree: ResultsTree,
    index: Index | None,
    run: RunRecord,
    req: ImportRequest,
    test: str,
    key: str,
    suites: list[ImportedSuite],
    when: str,
) -> JobSummary:
    """One job's record: its cases, files and diagnoses, judged for flakiness and muted by
    the request's known issues."""
    from hillab.plan.models import FlakyWindow
    from hillab.records.flaky import assess
    from hillab.records.mutes import find_mute

    job_id = new_id("job")
    alone = len(suites) == 1
    cases = (
        list(suites[0].cases)
        if alone
        else [
            CaseRecord(name=s.name, duration_ms=s.duration_ms, children=list(s.cases))
            for s in suites
        ]
    )
    leaves = _leaf_files(cases)
    record_files: list[str] = []
    att = tree.attempt_dir(run.run_id, job_id, 1) / "attachments"
    used: set[str] = set()
    for s in suites:
        for f in s.files:
            name = f.name if f.name not in used else f"{s.name}-{f.name}"
            name = _safe_name(name)
            used.add(name)
            atomic_write_bytes(att / name, f.content())
            rel = f"attachments/{name}"
            case = f.case if alone or f.case is None else f"{s.name}/{f.case}"
            leaf = leaves.get(case) if case is not None else None
            if leaf is not None:
                leaf.attachments.append(rel)
            else:
                record_files.append(rel)
    diagnoses: list[DiagnosisRecord] = []
    broken = [(p, c) for p, c in leaves.items() if c.status == "broken"]
    for path, leaf in broken[:DIAGNOSES_MAX]:
        diagnoses.append(
            DiagnosisRecord(
                code=IMPORT_ERROR,
                kind="test",
                message=f"{path}: {leaf.message or 'error'}"[:2000],
                phase=path[:500],
            )
        )
    if len(broken) > DIAGNOSES_MAX:
        diagnoses.append(
            DiagnosisRecord(
                code=IMPORT_ERROR,
                kind="test",
                message=f"and {len(broken) - DIAGNOSES_MAX} more cases with an <error>",
            )
        )
    statuses = [c.status for c in leaves.values()]
    if not statuses or all(s == "skipped" for s in statuses):
        status = "skipped"
    else:
        # as a native run decides (record format): a test diagnosis makes it broken
        status = "broken" if diagnoses else "failed" if "failed" in statuses else "passed"
    bad = [(p, c) for p, c in leaves.items() if c.status in ("failed", "broken")]
    message = None
    if bad:
        path, leaf = bad[0]
        first = (leaf.message or leaf.status or "").strip().splitlines()
        message = f"{len(bad)} of {len(leaves)} cases did not pass; {path}: " + (
            first[0][:300] if first else ""
        )
    elif not leaves:
        message = "the file has no test cases"
    started = _started(suites[0].started_at) or when
    rec = TestRecord(
        test_id=f"{req.plan}/{test}",
        job_id=job_id,
        attempt=1,
        run_id=run.run_id,
        variant=req.variant,
        runner="junit",
        target=req.target,
        status=status,  # type: ignore[arg-type]
        started_at=started,
        duration_ms=sum(s.duration_ms for s in suites)
        or sum(c.duration_ms for c in leaves.values()),
        message=message,
        cases=cases,
        diagnoses=diagnoses,
        attachments=record_files,
        labels=dict(req.labels),
        environment={
            "import": {
                "format": "junit",
                "file": req.source,
                "suites": [s.name for s in suites],
            }
        },
    )
    try:
        v = assess(
            rec,
            [],
            index=index,
            results=tree,
            plan=req.plan,
            test_id=test,
            repo=run.repo,
            commit=run.commit,
            dirty=False,
            window=FlakyWindow(),
        )
        rec.flaky, rec.flaky_evidence, rec.flaky_cases = v.flaky, v.evidence, v.cases
    except Exception:  # pragma: no cover - a broken index read must not fail the import
        log.warning("flaky look-back for %s failed", key, exc_info=True)
    # as a native job's (sched/job_attempts.py apply_mute): no station, so none to match
    issue = find_mute(
        req.known_issues, rec, test_id=test, variant=req.variant, target=req.target, station=None
    )
    rec.muted = issue.issue if issue is not None else None
    tree.write_record(rec)
    if index is not None:
        index.ingest_record(rec, run.commit)
    return JobSummary(
        job_id=job_id,
        key=key,
        kind="test",
        test_id=test,
        variant=req.variant,
        variant_kind=VARIANT_KIND,
        target=req.target,
        status=status,  # type: ignore[arg-type]
        flaky=rec.flaky,
        flaky_evidence=rec.flaky_evidence,
        flaky_cases=rec.flaky_cases,
        muted=rec.muted,
        attempts=1,
        diagnoses=sorted({d.code for d in diagnoses}),
    )


def _started(value: str | None) -> str | None:
    """A suite's timestamp as the record's ISO time (UTC when it says no zone), or None."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return iso(dt.astimezone(UTC))


def close_import(
    tree: ResultsTree,
    index: Index | None,
    run: RunRecord,
    *,
    now: datetime | None = None,
    note: str | None = None,
) -> RunRecord:
    """Judge the run's gate and finish it. No plan is read: one gate over every job, as for a
    plan that declares none. Closed already: nothing changes."""
    from hillab.records.gates import annotate_novelty, find_baseline, run_outcome, summaries_gate

    if run.outcome != "running":
        return run
    g = summaries_gate("all-jobs", run.jobs)
    g.kind = "tests"
    g.notes.append("imported results: one gate over every job")
    if note:
        g.notes.append(note)
    run.gates = [g]
    run.outcome = run_outcome(run.gates)  # type: ignore[assignment]
    run.baseline_run = find_baseline(index, run)
    baseline = None
    if run.baseline_run:
        try:
            baseline = tree.read_run(run.baseline_run)
        except (FileNotFoundError, ValueError):
            baseline = None
    annotate_novelty(run.jobs, baseline)
    run.finished_at = iso(now)
    tree.write_run(run)
    if index is not None:
        index.upsert_run(run)
    return run


def close_idle(
    tree: ResultsTree, index: Index, idle_s: float, *, now: datetime | None = None
) -> list[str]:
    """Close the imported runs no file has come to for ``idle_s`` seconds; their ids."""
    from hillab.util.timefmt import format_duration

    at = now or datetime.now(UTC)
    closed: list[str] = []
    for run_id in index.open_imports():
        try:
            run = tree.read_run(run_id)
        except (FileNotFoundError, ValueError):
            continue
        last = _started((run.imported.last_at if run.imported else None) or run.started_at)
        if last is None:
            continue
        idle = (at - datetime.fromisoformat(last.replace("Z", "+00:00"))).total_seconds()
        if idle < idle_s:
            continue
        close_import(
            tree,
            index,
            run,
            now=at,
            note=f"closed after {format_duration(idle_s)} with no new file",
        )
        closed.append(run_id)
    return closed
