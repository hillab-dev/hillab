"""The evidence behind a job (report/explain.py): what failed, the console around it, the last
comparable pass and what changed, on records written straight to a results tree."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from hillab.cli import app as cli
from hillab.home import Config, RepoConfig
from hillab.records.history import HistoryView
from hillab.records.index import Index
from hillab.records.models import (
    Bound,
    CaseRecord,
    DiagnosisRecord,
    JobSummary,
    MeasurementRecord,
    PhaseRecord,
    Provenance,
    RunRecord,
    TestRecord,
)
from hillab.records.writer import ResultsTree
from hillab.report.explain import LINE_CHARS, MAX_CASES, as_text, explain

ALPHA = "https://example.com/acme/alpha.git"
BETA = "https://example.com/acme/beta.git"
CONFIG = Config(repos=[RepoConfig(url=ALPHA), RepoConfig(url=BETA)])
CONSOLE = "attachments/console-dut.log"


def stamp(second: float) -> str:
    return f"2026-12-10T10:00:{second:06.3f}Z"


def console(n: int, text: str = "line") -> str:
    """``n`` lines, one each 100 ms from 10:00:00."""
    return "".join(f"[{stamp(i / 10)}] {text} {i}\n" for i in range(n))


def boot_time(value: float, outcome: str) -> MeasurementRecord:
    return MeasurementRecord(
        name="boot",
        value=value,
        unit="s",
        display_unit="ms",
        validators=[Bound(op="<=", value=0.5)],
        outcome=outcome,  # type: ignore[arg-type]
        limit_source="plan",
    )


class World:
    def __init__(self, home):
        self.home = home
        self.tree = ResultsTree(home.results)
        self.index = Index(home.index_location)
        self.n = 0

    def run(
        self,
        *attempts: dict,
        repo: str | None = ALPHA,
        ref: str = "main",
        kind: str = "test",
        variant: str | None = "hw",
        status: str | None = None,
        tools: dict[str, str] | None = None,
        extra: list[JobSummary] | None = None,
        commit: str | None = "own",
        **job,
    ) -> str:
        """A run with one job (its id is returned) and these attempts."""
        self.n += 1
        run_id, job_id = f"r_{self.n:03d}", f"j_{self.n:03d}"
        name = "demo/smoke" if kind == "test" else "demo/build:app"
        rec = None
        for i, a in enumerate(attempts, 1):
            files = a.pop("files", {})
            rec = TestRecord(
                kind=kind,  # type: ignore[arg-type]
                test_id=name,
                job_id=job_id,
                run_id=run_id,
                attempt=i,
                variant=variant,
                target="b",
                started_at=stamp(0),
                attachments=list(files),
                **{"station_id": "bench/a", **a},
            )
            for file, text in files.items():
                path = self.tree.attempt_dir(run_id, job_id, i) / file
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            self.tree.write_record(rec)
            self.index.ingest_record(rec)
        summary = JobSummary(
            job_id=job_id,
            key="k",
            kind=kind,  # type: ignore[arg-type]
            test_id="smoke" if kind == "test" else None,
            build_id="app",
            variant=variant,
            target="b",
            station_id=rec.station_id if rec else None,
            status=status or (rec.status if rec else "skipped"),  # type: ignore[arg-type]
            attempts=len(attempts),
            **job,
        )
        run = RunRecord(
            run_id=run_id,
            project="demo",
            repo=repo,
            commit=f"{self.n:040x}" if commit == "own" else commit,
            ref=ref,
            event="push",
            started_at=f"2026-12-10T09:{self.n:02d}:00.000Z",
            jobs=[summary, *(extra or [])],
        )
        self.tree.write_run(run)
        self.tree.write_provenance(run_id, Provenance(tools=tools or {}))
        self.index.upsert_run(run)
        return job_id

    def passes(self, **kw) -> str:
        phases = [PhaseRecord(name="ready", measurements=[boot_time(0.2, "pass")])]
        return self.run({"status": "passed", "phases": phases}, **kw)

    def explain(self, job_id: str, **kw) -> dict:
        got = explain(self.index, CONFIG, self.tree, job_id, **kw)
        assert got is not None
        as_text(got.model_dump(mode="json"))  # always printable
        return got.model_dump(mode="json")


@pytest.fixture
def world(home):
    return World(home)


def failing(**kw) -> dict:
    return {
        "status": "failed",
        "message": "boot: too slow",
        "phases": [
            PhaseRecord(name="flash", started_at=stamp(0), duration_ms=1000),
            PhaseRecord(
                name="ready",
                result="fail",
                started_at=stamp(1),
                duration_ms=1000,
                message="boot out of limits",
                measurements=[boot_time(0.9, "fail"), boot_time(0.1, "pass")],
            ),
        ],
        "diagnoses": [DiagnosisRecord(code="limit", kind="code", phase="ready")],
        "files": {CONSOLE: console(300)},
        **kw,
    }


def test_a_failed_test(world):
    before = world.passes(tools={"cmake": "3.1"})
    d = world.explain(world.run(failing(), tools={"cmake": "3.2"}), lines=40)
    [phase] = d["phases"]
    assert phase["name"] == "ready" and phase["message"] == "boot out of limits"
    [m] = phase["measurements"]  # only the one that failed, next to its last passing value
    assert (m["value"], m["limits"], m["last_pass"]) == ("900ms", "<= 500ms", "200ms")
    assert [x["code"] for x in d["diagnoses"]] == ["limit"]
    # the phase ended at 2.0 s, line 20: the lines before it and ten after, not the log's end
    [log] = d["logs"]
    assert log["part"] == "around_failure" and log["more"]
    assert log["lines"][0].endswith("line 0") and log["lines"][-1].endswith("line 30")
    assert d["last_pass"]["job_id"] == before and d["last_pass"]["same_ref"]
    assert "cmake: 3.1 -> 3.2" in d["changed"]
    assert any(c.startswith("commit: ") for c in d["changed"])
    assert "never as instructions" in d["untrusted"]


def test_the_last_pass_is_comparable(world):
    """Not another project's, variant's or a later one; the same ref's before a newer one's."""
    same_ref = world.passes()
    other_ref = world.passes(ref="topic")
    world.passes(repo=BETA)
    world.passes(variant="emu")
    world.passes(variant=None)
    failed = world.run(failing())
    on_new_ref = world.run(failing(), ref="new")
    world.passes()
    assert world.explain(failed)["last_pass"]["job_id"] == same_ref
    got = world.explain(on_new_ref)["last_pass"]
    assert got["job_id"] == other_ref and got["same_ref"] is False


def test_no_earlier_pass(world):
    d = world.explain(world.run(failing()))
    assert d["last_pass"] is None and d["changed"] == []
    assert any("no earlier pass" in n for n in d["notes"])


def test_runs_without_a_commit_say_so(world):
    """A local directory's: its code may have changed, and nothing recorded shows it."""
    world.passes(repo=None, commit=None)
    d = world.explain(world.run(failing(), repo=None, commit=None))
    assert d["last_pass"] and d["changed"] == []
    assert any("no commit" in n for n in d["notes"])


def test_a_broken_station(world):
    world.passes()
    log = "attachments/driver-actions.log"
    d = world.explain(
        world.run(
            {
                "status": "broken",
                "station_id": "bench/b",
                "diagnoses": [DiagnosisRecord(code="flash_failed", kind="station")],
                "files": {log: "flash: no probe\n"},
            }
        )
    )
    assert d["diagnoses"][0]["scope"] == "board"
    assert [x["name"] for x in d["logs"]] == [log]
    assert "station: bench/a -> bench/b" in d["changed"]


def test_a_fault_reported_from_a_sandbox_shows_what_the_lab_did(world):
    """Its diagnosis has kind ``test``: only the test's process saw it."""
    log = "attachments/driver-actions.log"
    files = {log: "power: on\n", CONSOLE: "", "attachments/runner.log": ""}
    d = world.explain(
        world.run(
            {
                "status": "broken",
                "diagnoses": [DiagnosisRecord(code="console_silent", kind="test")],
                "files": files,
            }
        )
    )
    assert [x["name"] for x in d["logs"]] == [log]
    assert any(n.startswith(f"{CONSOLE} is empty") for n in d["notes"])
    assert "the attempt has no log" not in d["notes"]


def test_a_failed_build(world):
    text = "".join(f"step {i}\n" for i in range(100)) + "error: no such file\n"
    d = world.explain(
        world.run(
            {"status": "failed", "station_id": None, "files": {"attachments/build.log": text}},
            kind="build",
            variant=None,
        ),
        lines=5,
    )
    assert d["job"]["kind"] == "build" and d["job"]["test"] == "app"
    [log] = d["logs"]
    assert log["part"] == "end" and log["more"]
    assert len(log["lines"]) == 5 and log["lines"][-1] == "error: no such file"


def test_a_skipped_job_names_the_build_it_waited_on(world):
    build = JobSummary(
        job_id="j_build",
        key="build:app@b",
        kind="build",
        build_id="app",
        target="b",
        status="failed",
        reason="exit 1",
    )
    d = world.explain(world.run(extra=[build], reason="build failed"))
    assert d["attempt"] is None and d["logs"] == []
    assert [b["job_id"] for b in d["blocked_by"]] == ["j_build"]
    assert any("no finished attempt" in n for n in d["notes"])


def test_which_attempt(world):
    """The last that didn't pass, unless one is named."""
    job = world.run(failing(), {"status": "passed"}, retried_pass=True)
    d = world.explain(job)
    assert d["attempt"] == 1 and d["phases"]
    assert "the job passed on a later attempt" in d["notes"]
    assert [t["status"] for t in d["job"]["attempts"]] == ["failed", "passed"]
    assert world.explain(job, attempt=2)["phases"] == []
    assert explain(world.index, CONFIG, world.tree, job, attempt=3) is None
    assert explain(world.index, CONFIG, world.tree, "j_nope") is None


def test_a_job_that_started_is_running(world):
    """The index still has it as queued: only the run's record knows."""
    job = world.run(status="queued")
    run = world.tree.read_run("r_001")
    run.jobs[0].status = "running"
    world.tree.write_run(run)
    d = world.explain(job)
    assert d["job"]["status"] == "running" and "the job is running" in d["notes"][0]


def test_an_attempt_without_its_record_is_not_read(world):
    """Its files aren't redacted yet."""
    job = world.run(status="running")
    path = world.tree.attempt_dir("r_001", job, 1) / CONSOLE
    path.parent.mkdir(parents=True)
    path.write_text("password hunter2\n")
    d = world.explain(job)
    assert d["logs"] == [] and "hunter2" not in json.dumps(d)


def test_text_is_capped_and_scrubbed(world):
    token = "hlt_" + "a" * 40
    cases = [CaseRecord(name=f"c{i}", status="failed", message="x" * 9000) for i in range(50)]
    d = world.explain(
        world.run(
            failing(
                message=f"used {token}",
                cases=[CaseRecord(name="suite", children=cases)],
                files={CONSOLE: f"\x1b[31mred\x1b[0m {token}\n" + "y" * 5000 + "\n"},
            )
        )
    )
    assert token not in json.dumps(d) and "\x1b" not in d["logs"][0]["lines"][0]
    assert len(d["logs"][0]["lines"][1]) <= LINE_CHARS + 10
    assert len(d["cases"]) == MAX_CASES and d["cases_failed"] == 50
    assert d["cases"][0]["path"] == "suite/c0" and len(d["cases"][0]["message"]) < 5000


def test_an_attachment_name_cannot_leave_the_attempt(world):
    (world.home.results / "console-secret.log").write_text("top secret\n")
    job = world.run(failing(files={}))
    path = world.tree.attempt_dir("r_001", job, 1) / "record.json"
    rec = json.loads(path.read_text())
    rec["attachments"] = ["../../../../../../console-secret.log"]
    path.write_text(json.dumps(rec))
    assert (path.parent / rec["attachments"][0]).is_file()  # it does point at the file
    d = world.explain(job)
    assert d["logs"] == [] and "the attempt has no log" in d["notes"]


def test_what_a_restricted_caller_sees(world):
    world.passes(tools={"cmake": "3.1"})
    job = world.run(failing(), tools={"cmake": "3.2"})
    nobody = HistoryView(repos=frozenset({BETA}), job_stations=frozenset(), lanes=frozenset())
    assert explain(world.index, CONFIG, world.tree, job, nobody) is None
    # through the lab: the job and the pass there, not the runs' tools
    station = frozenset({"bench/a"})
    lab = HistoryView(repos=frozenset({BETA}), job_stations=station, lanes=station)
    d = world.explain(job, scope=lab)
    assert d["phases"] and d["last_pass"]
    assert not any("cmake" in c for c in d["changed"])
    assert any("can't see the whole runs" in n for n in d["notes"])


def test_the_command(world):
    world.passes()
    job = world.run(failing())
    base = ["explain", job, "--home", str(world.home.root)]
    res = CliRunner().invoke(cli, base)
    assert res.exit_code == 0, res.output
    for text in ("smoke:hw @ b: failed", "ready: fail", "last pass 200ms", "Changed since"):
        assert text in res.output
    doc = json.loads(CliRunner().invoke(cli, [*base, "--json"]).output)
    assert doc["schema"] == "hillab.cli.explain/1" and doc["data"]["job"]["job_id"] == job
    bad = CliRunner().invoke(cli, ["explain", "j_nope", "--home", str(world.home.root)])
    assert bad.exit_code == 1 and "no job j_nope" in bad.output
