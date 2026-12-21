"""``hillab import junit``: JUnit XML from a team's own CI into runs (records/importer.py)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hillab.cli import app as cli
from hillab.records.importer import (
    IMPORT_ERROR,
    ImportedSuite,
    ImportRefused,
    ImportRequest,
    apply_import,
    close_idle,
    read_files,
    suite_test_id,
)
from hillab.records.index import Index
from hillab.records.writer import ResultsTree
from hillab.runners.caseutil import parse_junit, read_junit

COMMIT = "abcdef1234567890"
REPO = "https://example.com/acme/fw"

PYTEST_XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites name="pytest tests"><testsuite name="pytest" errors="1" failures="1" skipped="1"
 tests="4" time="1.5" timestamp="2026-12-01T10:00:00.000000+01:00">
<testcase classname="tests.test_board" name="test_boot" time="0.5">
<system-out>--------------------------------- Captured Log ---------------------------------

--------------------------------- Captured Out ---------------------------------
booted ok
</system-out><system-err>--------------------------------- Captured Err ---------------------------------

</system-err></testcase>
<testcase classname="tests.test_board" name="test_wifi" time="0.5">
<failure message="AssertionError: no AP">def test_wifi():
E   AssertionError: no AP</failure>
<system-out>[[ATTACHMENT|wifi.log]]</system-out></testcase>
<testcase classname="tests.test_board" name="test_flash" time="0.5">
<error message="failed on setup with &quot;RuntimeError: probe gone&quot;">trace</error>
<properties><property name="attachment" value="probe.txt"/></properties></testcase>
<testcase classname="tests.test_board" name="test_lte" time="0"><skipped message="no modem"/></testcase>
</testsuite></testsuites>
"""

# Twister's twister_report.xml: one suite per platform, the class repeated in the name
TWISTER_XML = """<?xml version='1.0' encoding='utf-8'?>
<testsuites><testsuite name="qemu_x86/atom" time="3" tests="2" failures="0" errors="0">
<testcase classname="kernel.common" name="kernel.common.bitfield" time="1"/>
<testcase classname="kernel.common" name="kernel.common.errno" time="2">
<failure message="failed" type="failure">assert</failure></testcase>
</testsuite></testsuites>
"""

NESTED_XML = """<testsuites><testsuite name="top">
<testcase name="a"/>
<testsuite name="inner"><testcase name="b"/><testcase name="c"><failure/></testcase></testsuite>
</testsuite></testsuites>
"""


def xml(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def leaves(cases):
    return {p: c.status for c in cases for p, c in c.leaves()}


def request(suites: list[ImportedSuite], **kw) -> ImportRequest:
    base = {
        "plan": "fw",
        "target": "esp32c3",
        "repo": REPO,
        "ref": "refs/heads/main",
        "commit": COMMIT,
        "source": "junit.xml",
    }
    return ImportRequest.model_validate({**base, **kw, "suites": suites})


def suites_of(tmp_path: Path, text: str, name: str = "junit.xml") -> list[ImportedSuite]:
    read, _ = read_files([xml(tmp_path, name, text)], tmp_path)
    return read[0][1]


@pytest.fixture
def tree(tmp_path):
    return ResultsTree(tmp_path / "results")


@pytest.fixture
def index(tmp_path):
    return Index(tmp_path / "index.db")


# ------------------------------------------------------------------ parsing
def test_pytest_file(tmp_path):
    (tmp_path / "wifi.log").write_text("scan: no AP")
    (tmp_path / "probe.txt").write_text("probe")
    read, warnings = read_files([xml(tmp_path, "esp32.xml", PYTEST_XML)], tmp_path)
    assert warnings == []
    [(name, [suite])] = read
    assert name == "esp32.xml" and suite.name == "pytest" and suite.duration_ms == 1500
    assert leaves(suite.cases) == {
        "tests.test_board.test_boot": "passed",
        "tests.test_board.test_wifi": "failed",
        "tests.test_board.test_flash": "broken",
        "tests.test_board.test_lte": "skipped",
    }
    wifi = suite.cases[1]
    assert wifi.message.startswith("AssertionError: no AP") and "def test_wifi" in wifi.message
    files = {f.name: (f.case, f.content()) for f in suite.files}
    assert files["wifi.log"] == ("tests.test_board.test_wifi", b"scan: no AP")
    assert files["probe.txt"] == ("tests.test_board.test_flash", b"probe")
    assert "booted ok" in files["tests.test_board.test_boot.system-out.txt"][1].decode()
    # pytest's empty "Captured Err" heading is no output
    assert "tests.test_board.test_boot.system-err.txt" not in files


def test_twister_file(tmp_path):
    [suite] = read_junit(xml(tmp_path, "twister.xml", TWISTER_XML), error_status="broken")
    assert suite.name == "qemu_x86/atom"
    assert leaves(suite.cases) == {
        "kernel.common.bitfield": "passed",
        "kernel.common.errno": "failed",
    }
    assert suite_test_id(suite.name) == "qemu_x86-atom"


def test_nested_suites_are_groups(tmp_path):
    [suite] = read_junit(xml(tmp_path, "n.xml", NESTED_XML))
    assert leaves(suite.cases) == {"a": "passed", "inner/b": "passed", "inner/c": "failed"}


def test_a_lone_testsuite_root(tmp_path):
    [suite] = read_junit(
        xml(tmp_path, "one.xml", '<testsuite name="s"><testcase name="x"/></testsuite>')
    )
    assert suite.name == "s" and leaves(suite.cases) == {"x": "passed"}


def test_the_command_runner_keeps_error_as_failed(tmp_path):
    [group] = parse_junit(xml(tmp_path, "p.xml", PYTEST_XML))
    assert leaves([group])["pytest/tests.test_board.test_flash"] == "failed"
    # another XML file in $HILLAB_OUT is no results, not an error
    assert parse_junit(xml(tmp_path, "other.xml", "<config/>")) == []


@pytest.mark.parametrize("text", ["<testsuites><testsuite", "<html/>", ""])
def test_bad_xml_is_refused(tmp_path, text):
    with pytest.raises(ValueError):
        read_files([xml(tmp_path, "bad.xml", text)], tmp_path)


def test_named_files_outside_the_import_directory_are_refused(tmp_path):
    inside = tmp_path / "ci"
    inside.mkdir()
    (tmp_path / "secret.txt").write_text("no")
    text = PYTEST_XML.replace("wifi.log", "../secret.txt").replace("probe.txt", "/etc/passwd")
    read, warnings = read_files([xml(inside, "x.xml", text)], inside)
    names = {f.name for f in read[0][1][0].files}
    assert "secret.txt" not in names and "passwd" not in names
    assert any("../secret.txt: refused" in w for w in warnings)
    assert any("/etc/passwd: refused" in w for w in warnings)


# ------------------------------------------------------------------ mapping
def test_a_suite_becomes_a_job(tmp_path, tree, index):
    (tmp_path / "wifi.log").write_text("scan")
    res = apply_import(tree, index, request(suites_of(tmp_path, PYTEST_XML), close=True))
    run = res.run
    assert (run.trigger, run.project, run.event, run.outcome) == (
        "import",
        "fw",
        "push",
        "incomplete",
    )
    [job] = run.jobs
    assert (job.key, job.status, job.variant_kind, job.station_id) == (
        "test:pytest:ci:esp32c3",
        "broken",
        "imported",
        None,
    )
    assert job.diagnoses == [IMPORT_ERROR] and job.attempts == 1
    rec = tree.read_record(tree.records(run.run_id)[0])
    assert rec.test_id == "fw/pytest" and rec.runner == "junit" and rec.station_id is None
    [d] = rec.diagnoses
    assert (d.code, d.kind) == (IMPORT_ERROR, "test")
    assert rec.started_at == "2026-12-01T09:00:00.000Z"
    wifi = next(c for c in rec.cases if c.name.endswith("test_wifi"))
    assert "attachments/wifi.log" in wifi.attachments
    att = tree.attempt_dir(run.run_id, job.job_id, 1) / "attachments" / "wifi.log"
    assert att.read_text() == "scan"
    assert run.gates[0].result == "unknown" and run.imported.files == ["junit.xml"]
    assert index.runs()[0]["trigger"] == "import"


def test_failures_fail_the_gate_and_test_overrides_the_suite_name(tmp_path, tree, index):
    res = apply_import(
        tree, index, request(suites_of(tmp_path, TWISTER_XML), test="kernel", close=True)
    )
    assert [j.key for j in res.run.jobs] == ["test:kernel:ci:esp32c3"]
    assert res.run.jobs[0].status == "failed" and res.run.outcome == "failed"
    assert res.run.jobs[0].novelty == "new (no baseline)"


def test_an_all_skipped_suite_is_skipped(tmp_path, tree, index):
    text = '<testsuite name="s"><testcase name="x"><skipped/></testcase></testsuite>'
    res = apply_import(tree, index, request(suites_of(tmp_path, text), close=True))
    assert res.run.jobs[0].status == "skipped" and res.run.outcome == "passed"


# ------------------------------------------------------------------ runs shared by a key
def test_jobs_sharing_a_key_share_a_run_until_it_is_closed(tmp_path, tree, index):
    ok = '<testsuite name="smoke"><testcase name="boot"/></testsuite>'
    a = apply_import(
        tree, index, request(suites_of(tmp_path, ok), target="esp32", run_key="gh-1-1")
    )
    b = apply_import(
        tree, index, request(suites_of(tmp_path, ok), target="nrf52", run_key="gh-1-1")
    )
    assert a.created and not b.created and a.run.run_id == b.run.run_id
    assert b.run.outcome == "running" and not b.closed
    # the same job twice is refused
    with pytest.raises(ImportRefused) as e:
        apply_import(
            tree, index, request(suites_of(tmp_path, ok), target="nrf52", run_key="gh-1-1")
        )
    assert e.value.status == 409
    # another commit under the key is refused
    with pytest.raises(ImportRefused):
        apply_import(
            tree,
            index,
            request(suites_of(tmp_path, ok), target="x", run_key="gh-1-1", commit="1234567"),
        )
    closed = apply_import(tree, index, request([], run_key="gh-1-1", close=True))
    assert closed.closed and closed.run.outcome == "passed"
    assert {j.target for j in closed.run.jobs} == {"esp32", "nrf52"}
    # a closed run takes no more
    with pytest.raises(ImportRefused) as e:
        apply_import(tree, index, request(suites_of(tmp_path, ok), target="c3", run_key="gh-1-1"))
    assert e.value.status == 409


def test_closing_an_unknown_key_is_404(tree, index):
    with pytest.raises(ImportRefused) as e:
        apply_import(tree, index, request([], run_key="nope", close=True))
    assert e.value.status == 404


def test_idle_runs_are_closed(tmp_path, tree, index):
    ok = '<testsuite name="smoke"><testcase name="boot"/></testsuite>'
    then = datetime(2026, 12, 1, 10, tzinfo=UTC)
    res = apply_import(tree, index, request(suites_of(tmp_path, ok), run_key="k"), now=then)
    assert close_idle(tree, index, 3600, now=then + timedelta(minutes=30)) == []
    assert close_idle(tree, index, 3600, now=then + timedelta(hours=2)) == [res.run.run_id]
    run = tree.read_run(res.run.run_id)
    assert run.outcome == "passed" and any("no new file" in n for n in run.gates[0].notes)


def test_flaky_across_two_imports_on_one_commit(tmp_path, tree, index):
    passing = '<testsuite name="smoke"><testcase name="boot"/><testcase name="wifi"/></testsuite>'
    failing = (
        '<testsuite name="smoke"><testcase name="boot"/>'
        '<testcase name="wifi"><failure message="no AP"/></testcase></testsuite>'
    )
    first = apply_import(tree, index, request(suites_of(tmp_path, passing), close=True))
    second = apply_import(tree, index, request(suites_of(tmp_path, failing), close=True))
    job = second.run.jobs[0]
    assert job.flaky and job.flaky_evidence == [first.run.run_id] and job.flaky_cases == ["wifi"]
    # another commit is no evidence
    third = apply_import(
        tree, index, request(suites_of(tmp_path, failing), commit="1234567abc", close=True)
    )
    assert not third.run.jobs[0].flaky


def test_imported_runs_never_touch_station_health(tmp_path, tree, index):
    res = apply_import(tree, index, request(suites_of(tmp_path, TWISTER_XML), close=True))
    assert all(a["station_id"] is None for a in index.recent_attempts())
    assert index.distinct_stations() == []
    assert not (tree.root / "stations").exists()
    from hillab.sched.repro import ReproError, request_body

    with pytest.raises(ReproError, match="imported"):
        request_body(res.run, res.run.jobs[0], by="me")


def test_an_open_import_outlives_a_daemon_restart(tmp_path, tree, index):
    from hillab.store import LOST, settle_unfinished

    ok = '<testsuite name="smoke"><testcase name="boot"/></testsuite>'
    res = apply_import(tree, index, request(suites_of(tmp_path, ok), run_key="k"))
    assert settle_unfinished(tree.root, LOST, index=index) == []
    assert tree.read_run(res.run.run_id).outcome == "running"


# ------------------------------------------------------------------ concurrent imports
def _import_one(home: str, xml_path: str, target: str) -> int:
    env = {**os.environ, "HILLAB_HOME": home}
    for k in [k for k in env if k.startswith(("GITHUB_", "GITLAB", "CI_"))]:
        env.pop(k)
    cmd = [sys.executable, "-c", "from hillab.cli import main; main()", "import", "junit", xml_path]
    cmd += ["--plan", "fw", "--target", target, "--run-key", "shared", "--repo", REPO]
    cmd += ["--commit", COMMIT, "--json"]
    return subprocess.run(cmd, env=env, capture_output=True, text=True, check=False).returncode


def test_concurrent_imports_share_one_run(tmp_path):
    ok = xml(tmp_path, "ok.xml", '<testsuite name="smoke"><testcase name="boot"/></testsuite>')
    home = tmp_path / "home"
    targets = [f"board{i}" for i in range(6)]
    # separate processes, as separate CI jobs on one machine: the home's writer lock decides
    with ThreadPoolExecutor(len(targets)) as pool:
        codes = list(pool.map(lambda t: _import_one(str(home), str(ok), t), targets))
    assert codes == [0] * len(targets)
    tree = ResultsTree(home / "results")
    [run_id] = tree.run_ids()
    assert sorted(j.target for j in tree.read_run(run_id).jobs) == targets


# ------------------------------------------------------------------ the command
def test_the_command_imports_and_closes_into_a_home(tmp_path, monkeypatch):
    for k in [k for k in os.environ if k.startswith(("GITHUB_", "GITLAB", "CI_", "HILLAB_URL"))]:
        monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "wifi.log").write_text("scan")
    f = xml(tmp_path, "esp32.xml", PYTEST_XML)
    home = tmp_path / "home"
    args = ["import", "junit", str(f), "--plan", "fw", "--target", "esp32", "--home", str(home)]
    args += ["--repo", REPO, "--commit", COMMIT, "--label", "owner=radio", "--json"]
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 3, r.output  # closed at once: incomplete (an <error>)
    data = json.loads(r.stdout)["data"]
    assert data["closed"] and data["outcome"] == "incomplete" and len(data["jobs"]) == 1
    assert (home / "report" / "index.html").exists()
    rec = ResultsTree(home / "results")
    assert rec.read_record(rec.records(data["run_id"])[0]).labels == {"owner": "radio"}


def test_the_command_links_the_run_to_its_ci_job(tmp_path, monkeypatch):
    for k in [k for k in os.environ if k.startswith(("GITHUB_", "GITLAB", "CI_", "HILLAB_"))]:
        monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HILLAB_CI_URL", "https://ci.example.com/job/42")
    f = xml(tmp_path, "esp32.xml", PYTEST_XML)
    home = tmp_path / "home"
    args = ["import", "junit", str(f), "--plan", "fw", "--target", "esp32", "--home", str(home)]
    args += ["--repo", REPO, "--commit", COMMIT, "--json"]
    r = CliRunner().invoke(cli, args)
    run_id = json.loads(r.stdout)["data"]["run_id"]
    assert ResultsTree(home / "results").read_run(run_id).ci_url == "https://ci.example.com/job/42"


def test_a_bad_ci_url_is_refused():
    with pytest.raises(ValueError):
        request([], ci_url="https://ci.example.com/<script>")


def test_the_command_refuses_without_a_target(tmp_path):
    f = xml(tmp_path, "x.xml", TWISTER_XML)
    r = CliRunner().invoke(
        cli, ["import", "junit", str(f), "--plan", "fw", "--home", str(tmp_path)]
    )
    assert r.exit_code == 2 and "--target" in r.output


# ------------------------------------------------------------------ the report
def test_an_imported_runs_failures_go_by_their_message(tmp_path, tree, index):
    """No lab diagnosed an imported run, so its failures are grouped by the first line of
    each case's message rather than shown as "failed: no diagnosis"."""
    from hillab.report.summary import case_causes

    twice = PYTEST_XML.replace(
        '<testcase classname="tests.test_board" name="test_lte"',
        '<testcase classname="tests.test_board" name="test_ble" time="0.1">'
        '<failure message="AssertionError: no AP">x</failure></testcase>'
        '<testcase classname="tests.test_board" name="test_lte"',
    )
    run = apply_import(tree, index, request(suites_of(tmp_path, twice), close=True)).run
    got = [(c.status, c.message, c.cases) for c in case_causes(tree, run)]
    assert got == [
        (
            "failed",
            "AssertionError: no AP",
            ["tests.test_board.test_wifi", "tests.test_board.test_ble"],
        ),
        (
            "broken",
            'failed on setup with "RuntimeError: probe gone"',
            ["tests.test_board.test_flash"],
        ),
    ]


def test_an_imported_run_page_shows_failures_by_message(tmp_path, monkeypatch):
    for k in [k for k in os.environ if k.startswith(("GITHUB_", "GITLAB", "CI_", "HILLAB_"))]:
        monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    f = xml(tmp_path, "esp32.xml", PYTEST_XML)
    home = tmp_path / "home"
    args = ["import", "junit", str(f), "--plan", "fw", "--target", "esp32", "--home", str(home)]
    args += ["--repo", REPO, "--commit", COMMIT, "--json"]
    run_id = json.loads(CliRunner().invoke(cli, args).stdout)["data"]["run_id"]
    page = (home / "report" / "runs" / f"{run_id}.html").read_text(encoding="utf-8")
    assert "Failures by message" in page and "AssertionError: no AP" in page
    assert "Failures by cause" not in page and "no diagnosis" not in page


# ------------------------------------------------------------------ known issues (mutes)
def _soon(days: int = 30) -> str:
    return (datetime.now(UTC).date() + timedelta(days=days)).isoformat()


def _issue(**kw) -> dict:
    return {"test": "smoke", "issue": "FW-42", "owner": "radio", "expires": _soon(), **kw}


SMOKE_FAIL = (
    '<testsuite name="smoke"><testcase name="boot"/>'
    '<testcase name="wifi"><failure message="no AP"/></testcase></testsuite>'
)
SMOKE_TWO_FAIL = (
    '<testsuite name="smoke"><testcase name="wifi"><failure message="no AP"/></testcase>'
    '<testcase name="ble"><failure message="no adv"/></testcase></testsuite>'
)


def test_a_known_issue_mutes_an_imported_failure(tmp_path, tree, index):
    res = apply_import(
        tree,
        index,
        request(
            suites_of(tmp_path, SMOKE_FAIL),
            known_issues=[_issue(test="smoke::wifi", match="no AP")],
            close=True,
        ),
    )
    [job] = res.run.jobs
    assert (job.status, job.muted) == ("failed", "FW-42")
    assert res.json()["jobs"][0]["muted"] == "FW-42"
    rec = tree.read_record(tree.records(res.run.run_id)[0])
    assert rec.status == "failed" and rec.muted == "FW-42"
    [gate] = res.run.gates
    assert gate.result == "passed" and gate.muted == ["test:smoke:ci:esp32c3 (FW-42)"]
    assert res.run.outcome == "passed"


def test_a_muted_job_counts_neither_way_in_a_shared_run(tmp_path, tree, index):
    mutes = [_issue(target="nrf*")]
    ok = '<testsuite name="other"><testcase name="boot"/></testsuite>'
    for target, text in (("nrf52", SMOKE_FAIL), ("nrf52", ok)):
        apply_import(
            tree,
            index,
            request(suites_of(tmp_path, text), target=target, run_key="k", known_issues=mutes),
        )
    closed = apply_import(tree, index, request([], run_key="k", close=True))
    assert closed.run.outcome == "passed"
    assert closed.run.gates[0].details == ["1 job passed", "muted: test:smoke:ci:nrf52 (FW-42)"]


def test_a_case_mute_leaves_another_failing_case_counted(tmp_path, tree, index):
    res = apply_import(
        tree,
        index,
        request(
            suites_of(tmp_path, SMOKE_TWO_FAIL),
            known_issues=[_issue(test="smoke::wifi")],
            close=True,
        ),
    )
    assert res.run.jobs[0].muted is None and res.run.outcome == "failed"


def test_an_expired_known_issue_mutes_nothing(tmp_path, tree, index):
    expired = _issue(expires=(datetime.now(UTC).date() - timedelta(days=1)).isoformat())
    res = apply_import(
        tree,
        index,
        request(suites_of(tmp_path, SMOKE_FAIL), known_issues=[expired], close=True),
    )
    assert res.run.jobs[0].muted is None and res.run.outcome == "failed"


def test_a_known_issue_for_another_target_mutes_nothing(tmp_path, tree, index):
    res = apply_import(
        tree,
        index,
        request(suites_of(tmp_path, SMOKE_FAIL), known_issues=[_issue(target="nrf*")], close=True),
    )
    assert res.run.jobs[0].muted is None and res.run.outcome == "failed"


def test_known_issues_are_checked_as_a_plans_are():
    with pytest.raises(ValueError, match="90 days"):
        request([], known_issues=[_issue(expires=_soon(400))])
    with pytest.raises(ValueError):
        request([], known_issues=[_issue(owner=None)])
    with pytest.raises(ValueError):
        request([], known_issues=[_issue()] * 201)


def _clean_env(monkeypatch, tmp_path):
    for k in [k for k in os.environ if k.startswith(("GITHUB_", "GITLAB", "CI_", "HILLAB_"))]:
        monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)


def test_the_command_reads_known_issues_from_a_plan_file(tmp_path, monkeypatch):
    _clean_env(monkeypatch, tmp_path)
    plan = tmp_path / "hillab.yaml"
    plan.write_text(
        'schema_version: "1"\nname: fw\ntests: []\nknown_issues:\n'
        f"  - test: smoke::wifi\n    issue: FW-42\n    owner: radio\n    expires: {_soon()}\n"
        "    match: no AP\n"
    )
    f = xml(tmp_path, "smoke.xml", SMOKE_FAIL)
    home = tmp_path / "home"
    args = ["import", "junit", str(f), "--plan", "fw", "--target", "esp32", "--home", str(home)]
    args += ["--repo", REPO, "--commit", COMMIT, "--known-issues", str(plan)]
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 0, r.output
    assert "failed   test:smoke:ci:esp32 (muted: FW-42)" in r.stdout
    assert "muted: test:smoke:ci:esp32 (FW-42)" in r.stdout


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (
            f"known_issues:\n  - test: smoke\n    issue: FW-42\n    expires: {_soon()}\n",
            ":2: known_issues.0.owner: Field required",
        ),
        (
            f"known_issues:\n  - test: smoke\n    issue: FW-42\n    owner: radio\n"
            f"    expires: {_soon(400)}\n",
            ":5: known_issues.0.expires: expires",
        ),
        ("tests: []\n", "has no known_issues: list"),
        ("known_issues: [\n", "known.yaml"),
    ],
)
def test_the_command_refuses_a_bad_known_issues_file(tmp_path, monkeypatch, text, said):
    _clean_env(monkeypatch, tmp_path)
    bad = tmp_path / "known.yaml"
    bad.write_text(text)
    f = xml(tmp_path, "smoke.xml", SMOKE_FAIL)
    args = ["import", "junit", str(f), "--plan", "fw", "--target", "esp32"]
    args += ["--home", str(tmp_path / "home"), "--known-issues", str(bad)]
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 2 and said in r.output and str(bad) in r.output, r.output
    assert not (tmp_path / "home" / "results").exists() or not list(
        (tmp_path / "home" / "results").rglob("run.json")
    )


def test_gate_details_count_jobs_in_the_singular_and_plural():
    from hillab.records.gates import summaries_gate
    from hillab.records.models import JobSummary

    def job(n: int) -> JobSummary:
        return JobSummary(job_id=f"j{n}", key=f"test:t{n}:ci", kind="test", status="passed")

    assert summaries_gate("all-jobs", [job(1)]).details == ["1 job passed"]
    assert summaries_gate("all-jobs", [job(1), job(2)]).details == ["2 jobs passed"]
