"""JUnit XML: one run's test jobs, for CI systems that read JUnit (GitLab, Jenkins and others).

One ``<testsuite>`` per test job, one ``<testcase>`` per case (a leaf of the final attempt's
``cases``). Statuses map as follows:

* ``passed``: a bare ``<testcase>``.
* ``failed`` (the code): ``<failure>``, with the case's message. A failure a plan's
  ``known_issues:`` entry mutes stays a ``<failure>``; its message names the issue.
* ``broken`` (the lab, or the test's own defect): ``<error>``, typed with the diagnosis code,
  its body the attempt's diagnoses.
* ``skipped``: ``<skipped>``, with the reason.

``suspect``, ``quarantined`` and ``drained`` are station states, not results: a job that a
failing station spoiled is ``broken``, so an ``<error>``. A job still queued or running (an
incomplete run) is ``<skipped>`` with that said. A job with no cases (or whose failure isn't in
any case: a setup or diagnosis failure) gets a testcase of its own, named after the test, so the
counts always agree with the job's status. Builds are left out: a failed build's tests are
``skipped`` and say why.

The element order and attributes follow the schema GitLab and Jenkins read (Jenkins'
``junit-10.xsd``): ``properties`` first, attributes only where that schema has them.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

from hillab.records.models import CaseRecord, JobSummary, RunRecord, TestRecord
from hillab.records.writer import ResultsTree

# characters XML 1.0 can't carry (a console's control bytes)
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
MESSAGE_MAX = 500  # a message attribute; the full text goes in the element's body


def _text(s: str | None) -> str:
    return _BAD_XML.sub("", s or "")


def _secs(ms: int) -> str:
    return f"{ms / 1000:.3f}"


def _timestamp(iso: str | None) -> str | None:
    """Jenkins' schema: ``YYYY-MM-DDTHH:MM:SS``, no zone or fraction (UTC here)."""
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def latest_record(tree: ResultsTree, run_id: str, job_id: str) -> TestRecord | None:
    paths = sorted(
        (tree.job_dir(run_id, job_id) / "attempts").glob("*/record.json"),
        key=lambda p: int(p.parent.name) if p.parent.name.isdigit() else 0,
    )
    for p in reversed(paths):
        try:
            return tree.read_record(p)
        except (OSError, ValueError):
            continue
    return None


def suite_name(job: JobSummary) -> str:
    name = job.test_id or job.key
    if job.variant:
        name += f":{job.variant}"
    if job.target:
        name += f" @ {job.target}"
    return name


class _Counts:
    def __init__(self) -> None:
        self.tests = self.failures = self.errors = self.skipped = 0
        self.ms = 0

    def add(self, other: _Counts) -> None:
        self.tests += other.tests
        self.failures += other.failures
        self.errors += other.errors
        self.skipped += other.skipped
        self.ms += other.ms

    def attrs(self) -> dict[str, str]:
        return {
            "tests": str(self.tests),
            "failures": str(self.failures),
            "errors": str(self.errors),
            "skipped": str(self.skipped),
            "time": _secs(self.ms),
        }


def _diagnoses(job: JobSummary, rec: TestRecord | None) -> tuple[str, str]:
    """``(type, body)`` of a ``broken`` job's error: its first diagnosis code, and every
    diagnosis, one per line."""
    if rec is not None and rec.diagnoses:
        real = [d for d in rec.diagnoses if d.kind != "info"] or rec.diagnoses
        lines = [f"{d.code} ({d.kind}): {d.message}".rstrip(": ") for d in rec.diagnoses]
        return real[0].code, "\n".join(lines)
    if job.diagnoses:
        return job.diagnoses[0], "\n".join(job.diagnoses)
    return "broken", ""


def _case(
    suite: ET.Element,
    counts: _Counts,
    *,
    name: str,
    classname: str,
    status: str,
    ms: int,
    message: str | None,
    job: JobSummary,
    rec: TestRecord | None,
) -> None:
    tc = ET.SubElement(
        suite, "testcase", {"name": _text(name), "classname": _text(classname), "time": _secs(ms)}
    )
    counts.tests += 1
    counts.ms += ms
    msg = _text(message)
    if status == "failed":
        if job.muted:
            msg = f"known issue {job.muted}: {msg or 'failed'}"
        el = ET.SubElement(tc, "failure", {"message": (msg or "failed")[:MESSAGE_MAX]})
        el.set("type", "failed")
        el.text = msg or None
        counts.failures += 1
    elif status == "broken":
        code, body = _diagnoses(job, rec)
        head = msg or body.split("\n", 1)[0] or "broken"
        el = ET.SubElement(tc, "error", {"message": _text(head)[:MESSAGE_MAX], "type": code})
        el.text = _text("\n".join(x for x in (msg, body) if x)) or None
        counts.errors += 1
    elif status == "skipped":
        ET.SubElement(tc, "skipped", {"message": (msg or "skipped")[:MESSAGE_MAX]})
        counts.skipped += 1
    elif status in ("queued", "running"):
        ET.SubElement(tc, "skipped", {"message": f"not finished: still {status}"})
        counts.skipped += 1


def _properties(suite: ET.Element, run: RunRecord, job: JobSummary, rec: TestRecord | None) -> None:
    props = {
        "hillab.run_id": run.run_id,
        "hillab.job_id": job.job_id,
        "hillab.status": job.status,
        "hillab.attempts": str(job.attempts),
        "hillab.station": job.station_id,
        "hillab.commit": run.commit,
        "hillab.flaky": "true" if job.flaky else None,
        "hillab.retried_pass": "true" if job.retried_pass else None,
        "hillab.muted": job.muted,
        "hillab.provider": rec.provider if rec else None,
        "hillab.runner": rec.runner if rec else None,
    }
    el = ET.SubElement(suite, "properties")
    for k, v in props.items():
        if v:
            ET.SubElement(el, "property", {"name": k, "value": _text(str(v))})


def _suite(run: RunRecord, job: JobSummary, rec: TestRecord | None) -> tuple[ET.Element, _Counts]:
    name = suite_name(job)
    attrs = {"name": _text(name), "id": job.job_id}
    if job.station_id:
        attrs["hostname"] = _text(job.station_id)
    stamp = _timestamp(rec.started_at if rec else None)
    if stamp:
        attrs["timestamp"] = stamp
    suite = ET.Element("testsuite", attrs)
    _properties(suite, run, job, rec)
    counts = _Counts()
    short = (job.test_id or job.key).rsplit("/", 1)[-1]
    leaves: list[tuple[str, CaseRecord]] = []
    if rec is not None and job.status not in ("queued", "running"):
        for c in rec.cases:
            leaves.extend(c.leaves())
    for path, c in leaves:
        _case(
            suite,
            counts,
            name=path,
            classname=name,
            status=c.status or job.status,
            ms=c.duration_ms,
            message=c.message,
            job=job,
            rec=rec,
        )
    shown = {c.status or job.status for _, c in leaves}
    if not leaves or (job.status in ("failed", "broken") and job.status not in shown):
        _case(
            suite,
            counts,
            name=short,
            classname=name,
            status=job.status,
            ms=0 if leaves else (rec.duration_ms if rec else 0),
            message=(rec.message if rec else None) or job.reason,
            job=job,
            rec=rec,
        )
    if rec is not None and rec.duration_ms > counts.ms:
        counts.ms = rec.duration_ms  # the job's time, setup and teardown included
    suite.attrib.update(counts.attrs())
    return suite, counts


def to_xml(run: RunRecord, tree: ResultsTree) -> ET.Element:
    root = ET.Element("testsuites", {"name": f"hillab {run.run_id}"})
    total = _Counts()
    for job in run.jobs:
        if job.kind != "test":
            continue
        rec = (
            None
            if job.status in ("queued", "running")
            else latest_record(tree, run.run_id, job.job_id)
        )
        suite, counts = _suite(run, job, rec)
        root.append(suite)
        total.add(counts)
    root.attrib.update(total.attrs())
    return root


class JunitExporter:
    """``hillab report --format junit``: ``junit-<run-id>.xml``."""

    name = "junit"

    def write(self, run: RunRecord, tree: ResultsTree, out_dir: Path) -> list[Path]:
        root = to_xml(run, tree)
        ET.indent(root)
        path = out_dir / f"junit-{run.run_id}.xml"
        tmp = path.with_suffix(".tmp")
        ET.ElementTree(root).write(tmp, encoding="UTF-8", xml_declaration=True)
        tmp.replace(path)
        return [path]
