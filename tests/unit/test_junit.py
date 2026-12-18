"""The JUnit XML exporter and the ``hillab.reporters`` seam."""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hillab.records.models import (
    CaseRecord,
    DiagnosisRecord,
    JobSummary,
    RunRecord,
    TestRecord,
)
from hillab.records.writer import ResultsTree
from hillab.report import exporters
from hillab.report.junit import JunitExporter, to_xml

RUN = "r_01JFAKEFAKEFAKEFAKEFAKEFAK"
STARTED = "2026-12-18T10:00:00.250Z"

# The shape GitLab and Jenkins read (Jenkins' junit-10.xsd): which children and attributes each
# element may have, and which attributes it must have.
SCHEMA: dict[str, tuple[set[str], set[str], set[str]]] = {
    "testsuites": ({"testsuite"}, {"name", "time", "tests", "failures", "errors", "skipped", "disabled"}, set()),
    "testsuite": (
        {"properties", "testcase", "system-out", "system-err"},
        {"name", "tests", "failures", "errors", "time", "disabled", "skipped", "timestamp",
         "hostname", "id", "package", "file", "log", "url", "version", "group"},
        {"name", "tests"},
    ),
    "properties": ({"property"}, set(), set()),
    "property": (set(), {"name", "value"}, {"name", "value"}),
    "testcase": (
        {"skipped", "error", "failure", "system-out", "system-err"},
        {"name", "assertions", "time", "classname", "status", "class", "file", "line", "log",
         "group", "url"},
        {"name"},
    ),
    "failure": (set(), {"message", "type"}, set()),
    "error": (set(), {"message", "type"}, set()),
    "skipped": (set(), {"message"}, set()),
}  # fmt: skip
ORDER = ["properties", "testcase", "system-out", "system-err"]


def check_shape(el: ET.Element) -> None:
    children, allowed, required = SCHEMA[el.tag]
    assert set(el.attrib) <= allowed, (el.tag, set(el.attrib) - allowed)
    assert required <= set(el.attrib), (el.tag, required - set(el.attrib))
    for c in el:
        assert c.tag in children, (el.tag, c.tag)
        check_shape(c)
    if el.tag == "testsuite":
        tags = [ORDER.index(c.tag) for c in el]
        assert tags == sorted(tags), "testsuite children out of the schema's order"
        assert sum(1 for c in el if c.tag == "properties") <= 1
        for n in ("tests", "failures", "errors", "skipped"):
            assert el.get(n, "0").isdigit()
        assert int(el.get("tests", "0")) == sum(1 for c in el if c.tag == "testcase")
    if el.tag == "testcase":
        assert sum(1 for c in el if c.tag in ("skipped", "error", "failure")) <= 1
    if el.get("timestamp"):
        assert len(el.get("timestamp", "")) == 19 and el.get("timestamp", "")[10] == "T"


def leaf(name: str, status: str, msg: str | None = None, ms: int = 10) -> CaseRecord:
    return CaseRecord(name=name, status=status, duration_ms=ms, message=msg)  # type: ignore[arg-type]


def record(job_id: str, status: str, **kw) -> TestRecord:
    return TestRecord(
        test_id=kw.pop("test_id", f"plan/{job_id}"),
        job_id=job_id,
        run_id=RUN,
        status=status,  # type: ignore[arg-type]
        started_at=STARTED,
        **kw,
    )


def job(job_id: str, status: str, **kw) -> JobSummary:
    return JobSummary(
        job_id=job_id,
        key=f"test:{job_id}",
        kind=kw.pop("kind", "test"),
        test_id=f"plan/{job_id}",
        status=status,  # type: ignore[arg-type]
        attempts=1,
        **kw,
    )


@pytest.fixture
def tree(tmp_path: Path) -> ResultsTree:
    t = ResultsTree(tmp_path / "results")
    recs = [
        record(
            "unit",
            "failed",
            duration_ms=900,
            cases=[
                CaseRecord(
                    name="kernel",
                    children=[
                        leaf("test_ok", "passed"),
                        leaf("test_bad", "failed", "assert 1 == 2"),
                    ],
                ),
                leaf("test_skip", "skipped", "not on this board"),
            ],
        ),
        record(
            "smoke",
            "broken",
            message="flash failed",
            diagnoses=[
                DiagnosisRecord(code="flash_failed", kind="station", message="probe gone\x07"),
                DiagnosisRecord(code="retried", kind="info", message="on rig-2"),
            ],
        ),
        record("muted", "failed", cases=[leaf("t", "failed", "known")]),
        record("setup", "failed", message="fixture boot failed", cases=[leaf("t", "passed")]),
        record("plain", "passed", duration_ms=1500),
    ]
    for r in recs:
        t.write_record(r)
    run = RunRecord(
        run_id=RUN,
        project="demo",
        event="push",
        commit="abc123",
        jobs=[
            job("build", "passed", kind="build"),
            job("unit", "failed", station_id="rig-1", flaky=True),
            job("smoke", "broken", diagnoses=["flash_failed"]),
            job("muted", "failed", muted="BUG-7"),
            job("setup", "failed"),
            job("plain", "passed", variant="hw", target="frdm"),
            job("later", "queued"),
            job("skipped", "skipped", reason="build failed"),
        ],
    )
    t.write_run(run)
    return t


def suites(tree: ResultsTree) -> dict[str, ET.Element]:
    root = to_xml(tree.read_run(RUN), tree)
    check_shape(root)
    return {s.get("id", ""): s for s in root}


def outcome(tc: ET.Element) -> str:
    return next((c.tag for c in tc if c.tag in ("failure", "error", "skipped")), "passed")


def test_a_suite_per_test_job_and_a_case_per_leaf(tree):
    root = to_xml(tree.read_run(RUN), tree)
    check_shape(root)
    s = {x.get("id"): x for x in root}
    assert "build" not in s  # builds are left out
    assert len(s) == 7
    cases = {tc.get("name"): outcome(tc) for tc in s["unit"].iter("testcase")}
    assert cases == {
        "kernel/test_ok": "passed",
        "kernel/test_bad": "failure",
        "test_skip": "skipped",
    }
    counts = {k: s["unit"].get(k) for k in ("tests", "failures", "errors", "skipped")}
    assert counts == {"tests": "3", "failures": "1", "errors": "0", "skipped": "1"}
    assert s["unit"].get("hostname") == "rig-1"
    assert s["unit"].get("timestamp") == "2026-12-18T10:00:00"
    assert s["unit"].get("time") == "0.900"  # the job's time, not only the cases'
    props = {p.get("name"): p.get("value") for p in s["unit"].iter("property")}
    assert props["hillab.flaky"] == "true" and props["hillab.commit"] == "abc123"
    assert root.get("tests") == str(sum(int(x.get("tests", "0")) for x in root))


def test_broken_is_an_error_with_the_diagnosis(tree):
    (tc,) = suites(tree)["smoke"].iter("testcase")
    err = tc.find("error")
    assert err is not None and err.get("type") == "flash_failed"
    assert err.get("message") == "flash failed"
    assert "flash_failed (station): probe gone" in (err.text or "")
    assert "\x07" not in (err.text or "")  # control characters XML can't carry are dropped
    assert "retried (info): on rig-2" in (err.text or "")


def test_a_muted_failure_stays_a_failure_and_names_the_issue(tree):
    (tc,) = suites(tree)["muted"].iter("testcase")
    f = tc.find("failure")
    assert f is not None and f.get("message", "").startswith("known issue BUG-7: known")


def test_a_failure_outside_the_cases_gets_a_case_of_its_own(tree):
    cases = {tc.get("name"): (outcome(tc), tc) for tc in suites(tree)["setup"].iter("testcase")}
    assert cases["t"][0] == "passed"
    assert cases["setup"][0] == "failure"
    assert cases["setup"][1].find("failure").get("message") == "fixture boot failed"  # type: ignore[union-attr]


def test_jobs_without_cases_and_unfinished_jobs(tree):
    s = suites(tree)
    (plain,) = s["plain"].iter("testcase")
    assert outcome(plain) == "passed" and plain.get("time") == "1.500"
    assert s["plain"].get("name") == "plan/plain:hw @ frdm"
    (later,) = s["later"].iter("testcase")
    assert later.find("skipped").get("message") == "not finished: still queued"  # type: ignore[union-attr]
    (skipped,) = s["skipped"].iter("testcase")
    assert skipped.find("skipped").get("message") == "build failed"  # type: ignore[union-attr]


def test_the_exporter_writes_a_file_that_parses(tree, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (path,) = JunitExporter().write(tree.read_run(RUN), tree, out)
    assert path.name == f"junit-{RUN}.xml"
    assert path.read_bytes().startswith(b"<?xml version='1.0' encoding='UTF-8'?>")
    check_shape(ET.parse(path).getroot())


def test_junit_is_registered_and_html_is_reserved():
    exporters.clear()
    assert "junit" in exporters.names()
    assert isinstance(exporters.get("junit"), JunitExporter)
    assert exporters.get("html") is None


def test_a_broken_or_misnamed_exporter_is_ignored(monkeypatch):
    class EP:
        def __init__(self, name, value, obj):
            self.name, self.value, self._obj = name, value, obj

        def load(self):
            if isinstance(self._obj, Exception):
                raise self._obj
            return self._obj

    class Good:
        name = "csv"

        def write(self, run, tree, out_dir):
            return []

    class Misnamed:
        name = "other"

        def write(self, run, tree, out_dir):
            return []

    eps = [
        EP("csv", "a:Good", Good),
        EP("csv", "b:Good", Good),  # a second registration: the first wins
        EP("bad", "c:X", ImportError("nope")),
        EP("misnamed", "d:M", Misnamed),
        EP("html", "e:H", Good),
    ]
    from hillab.util import registry

    monkeypatch.setattr(registry, "entry_points", lambda group: eps)
    exporters.clear()
    try:
        assert exporters.names() == ["csv"]
    finally:
        exporters.clear()


def test_report_format_junit_on_the_cli(tree, tmp_path):
    from hillab.cli import app
    from hillab.home import Home

    h = Home.resolve(tmp_path / "home").ensure()
    shutil.copytree(tree.root, h.results, dirs_exist_ok=True)
    out = tmp_path / "junit"
    r = CliRunner().invoke(
        app, ["report", "--format", "junit", "--out", str(out), "--home", str(h.root)]
    )
    assert r.exit_code == 0, r.output
    assert (out / f"junit-{RUN}.xml").exists()
    r = CliRunner().invoke(app, ["report", "-f", "junit", "--run", "r_nope", "--home", str(h.root)])
    assert r.exit_code == 1 and "no run 'r_nope'" in r.output
    r = CliRunner().invoke(app, ["report", "-f", "xml", "--home", str(h.root)])
    assert r.exit_code == 2 and "known: html, junit" in r.output
    r = CliRunner().invoke(app, ["report", "--run", RUN, "--home", str(h.root)])
    assert r.exit_code == 2
    r = CliRunner().invoke(app, ["report", "-f", "junit", "--json", "--home", str(h.root)])
    assert r.exit_code == 0 and f'"run_id": "{RUN}"' in r.output
    assert (h.report_dir / "junit" / f"junit-{RUN}.xml").exists()
