"""One case's history (records/history.py: ``case_history``, ``series_cases``): the index picks
the jobs, the records give each case's status, on both index backends."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta

import pytest

from hillab.home import Config, RepoConfig
from hillab.records import history as h
from hillab.records.history import HistoryView, Window
from hillab.records.index import Index
from hillab.records.models import CaseRecord, JobSummary, RunRecord, TestRecord
from hillab.records.writer import ResultsTree

ALPHA = "https://example.com/acme/alpha.git"
BETA = "https://example.com/acme/beta.git"
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
CONFIG = Config(repos=[RepoConfig(url=ALPHA), RepoConfig(url=BETA)])
BOOT = "tests/test_boot.py/test_boot"
UART = "tests/test_uart.py/test_echo"


def at(minutes: float) -> str:
    t = datetime(2026, 12, 10, 10, 0, tzinfo=UTC) + timedelta(minutes=minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def tree(leaves: dict[str, str | tuple[str, int, str | None]]) -> list[CaseRecord]:
    """Case records from ``{path: status}`` or ``{path: (status, ms, message)}``."""
    root: dict = {}
    for path, v in leaves.items():
        status, ms, msg = (v, 5, None) if isinstance(v, str) else v
        node = root
        *groups, leaf = path.split("/")
        for g in groups:
            node = node.setdefault(g, {})
        node[leaf] = CaseRecord(name=leaf, status=status, duration_ms=ms, message=msg)  # type: ignore[arg-type]

    def build(name: str, v) -> CaseRecord:
        if isinstance(v, CaseRecord):
            return v
        return CaseRecord(name=name, children=[build(k, x) for k, x in v.items()])

    return [build(k, v) for k, v in root.items()]


class Lab:
    """Runs of one test (``suite``) written to the results tree and the index."""

    def __init__(self, idx: Index, results: ResultsTree):
        self.idx, self.results, self.n = idx, results, 0

    def run(
        self,
        tries: list[tuple[str, dict]],
        *,
        repo: str | None = ALPHA,
        minute: float | None = None,
        flaky_cases: list[str] | None = None,
        target: str = "b",
        station: str | None = "lab/a",
    ) -> str:
        """``tries``: per attempt, (its status, its leaves)."""
        self.n += 1
        run_id, job_id = f"r_{self.n:03d}", f"j_{self.n:03d}"
        minute = self.n if minute is None else minute
        for n, (status, leaves) in enumerate(tries, 1):
            rec = TestRecord(
                test_id="demo/suite",
                job_id=job_id,
                attempt=n,
                run_id=run_id,
                status=status,  # type: ignore[arg-type]
                started_at=at(minute + n / 10),
                duration_ms=1000,
                variant="hw",
                target=target,
                station_id=station,
                cases=tree(leaves),
            )
            self.results.write_record(rec)
            self.idx.ingest_record(rec)
        self.idx.upsert_run(
            RunRecord(
                run_id=run_id,
                project="demo",
                repo=repo,
                event="push",
                ref="main",
                outcome="passed",
                commit=f"{self.n:040d}",
                started_at=at(minute),
                jobs=[
                    JobSummary(
                        job_id=job_id,
                        key="test:suite:hw",
                        kind="test",
                        test_id="suite",
                        variant="hw",
                        variant_kind="hardware",
                        target=target,
                        station_id=station,
                        status=tries[-1][0],  # type: ignore[arg-type]
                        attempts=len(tries),
                        flaky=bool(flaky_cases),
                        flaky_cases=flaky_cases or [],
                    )
                ],
            )
        )
        return run_id


@pytest.fixture
def lab(index_location, tmp_path):
    return Lab(Index(index_location), ResultsTree(tmp_path / "results"))


def history(lab: Lab, case: str, **kw):
    window = kw.pop("window", Window())
    return h.case_history(lab.idx, CONFIG, lab.results, "suite", case, window, now=NOW, **kw)


def test_a_cases_rows_and_figures(lab):
    lab.run([("passed", {BOOT: ("passed", 40, None), UART: "passed"})])
    lab.run([("failed", {BOOT: ("failed", 90, "assert 3 == 4"), UART: "passed"})])
    lab.run([("passed", {UART: "passed"})])  # the boot test didn't run
    r4 = lab.run([("passed", {BOOT: ("passed", 60, None), UART: "passed"})])
    got = history(lab, BOOT)
    (s,) = got["series"]
    assert got["case"] == s["case"] == BOOT and "candidates" not in got and got["found"]
    assert (s["project"], s["test"], s["variant"], s["target"]) == ("alpha", "suite", "hw", "b")
    assert [r["status"] for r in s["rows"]] == ["passed", "failed", "passed"]
    assert s["rows"][0]["run_id"] == r4 and s["absent"] == 1
    assert s["rows"][1]["message"] == "assert 3 == 4" and s["rows"][1]["duration_ms"] == 90
    assert s["rows"][1]["job_status"] == "failed" and s["rows"][1]["station"] == "lab/a"
    sm = s["summary"]
    assert (sm["runs"], sm["passed"], sm["failed"], sm["pass_rate"]) == (3, 2, 1, 0.6667)
    assert sm["first_try"] == 2 and sm["duration_ms"]["median"] == 50
    assert sm["stations"] == [
        {"id": "lab/a", "attempts": 3, "passed": 2, "failed": 1, "broken": 0, "median_ms": 50}
    ]
    assert "flaky_cases" not in sm and "muted" not in sm and sm["emulated"] is None


def test_a_case_in_a_broken_attempt_is_broken_not_failed(lab):
    lab.run([("passed", {BOOT: "passed"})])
    lab.run([("broken", {BOOT: ("failed", 5, "no console")})])
    lab.run([("broken", {BOOT: "skipped"})])
    (s,) = history(lab, BOOT)["series"]
    assert [(r["status"], r["recorded"]) for r in s["rows"]] == [
        ("skipped", "skipped"),
        ("broken", "failed"),
        ("passed", "passed"),
    ]
    sm = s["summary"]
    assert (sm["failed"], sm["broken"], sm["other"], sm["pass_rate"]) == (0, 1, 1, 1.0)


def test_retries_flaky_and_a_retried_pass(lab):
    lab.run(
        [
            ("failed", {BOOT: "failed", UART: "passed"}),
            ("passed", {BOOT: "passed", UART: "passed"}),
        ],
        flaky_cases=[BOOT],
    )
    lab.run([("broken", {BOOT: "failed"}), ("passed", {BOOT: "passed", UART: "passed"})])
    boot = history(lab, BOOT)["series"][0]
    newest, oldest = boot["rows"]
    assert oldest["retried_pass"] and oldest["flaky"] and oldest["attempts"] == 2
    assert [t["status"] for t in oldest["tries"]] == ["failed", "passed"]
    # the lab's failure before a pass is no retried pass
    assert not newest["retried_pass"] and [t["status"] for t in newest["tries"]] == [
        "broken",
        "passed",
    ]
    sm = boot["summary"]
    assert (sm["retried"], sm["retried_pass"], sm["flaky"], sm["first_try"]) == (2, 1, 1, 0)
    assert sm["flaky_rate"] == 0.5
    uart = history(lab, UART)["series"][0]
    assert not any(r["flaky"] or r["retried_pass"] for r in uart["rows"])
    assert [t["status"] for t in uart["rows"][0]["tries"]] == [None, "passed"]


def test_a_case_named_by_the_end_of_its_path(lab):
    lab.run([("passed", {BOOT: "passed", UART: "passed", "other/test_boot": "passed"})])
    assert history(lab, "test_echo")["case"] == UART
    assert history(lab, "test_uart.py/test_echo")["case"] == UART
    several = history(lab, "test_boot")
    assert several["series"] == [] and several["candidates"] == ["other/test_boot", BOOT]
    assert history(lab, "uart")["case"] == UART  # a part of one path only
    none = history(lab, "nope")
    assert none["candidates"] == [] and none["series"] == [] and none["found"]


def test_the_window_and_the_scope_are_the_jobs(lab):
    lab.run([("passed", {BOOT: "passed"})], minute=1)
    lab.run([("failed", {BOOT: "failed"})], minute=50, repo=BETA)
    lab.run([("failed", {BOOT: "failed"})], minute=100)
    since = history(lab, BOOT, window=Window(since=at(30)))
    assert sorted((s["project"], len(s["rows"])) for s in since["series"]) == [
        ("alpha", 1),
        ("beta", 1),
    ]
    (one,) = history(lab, BOOT, window=Window(project="alpha", limit=1))["series"]
    assert one["truncated"] and [r["status"] for r in one["rows"]] == ["failed"]
    beta_only = HistoryView(repos=frozenset({BETA}))
    (seen,) = history(lab, BOOT, scope=beta_only)["series"]
    assert seen["project"] == "beta"
    nobody = history(lab, BOOT, scope=HistoryView(repos=frozenset()))
    assert not nobody["found"] and nobody["series"] == []


def test_an_unreadable_record_leaves_the_case_out(lab):
    lab.run([("passed", {BOOT: "passed"})])
    r2 = lab.run([("failed", {BOOT: "failed"})])
    (lab.results.attempt_dir(r2, "j_002", 1) / "record.json").write_text("{not json")
    (s,) = history(lab, BOOT)["series"]
    assert [r["status"] for r in s["rows"]] == ["passed"] and s["absent"] == 1


def test_a_series_cases_listed(lab):
    lab.run([("passed", {BOOT: "passed", UART: ("passed", 10, None)})])
    lab.run([("failed", {BOOT: "failed", UART: ("passed", 30, None)})], flaky_cases=[BOOT])
    lab.run([("broken", {BOOT: "failed"})])
    got = h.series_cases(lab.idx, CONFIG, lab.results, "suite", now=NOW)
    (s,) = got["series"]
    assert got["found"] and s["runs"] == 3
    boot, uart = s["cases"]
    assert boot == {
        "path": BOOT,
        "latest": "broken",
        "latest_run": "r_003",
        "previous": "failed",
        "runs": 3,
        "passed": 1,
        "failed": 1,
        "broken": 1,
        "other": 0,
        "pass_rate": 0.5,
        "flaky": 1,
        "retried_pass": 0,
        "median_ms": 5,
    }
    assert (uart["path"], uart["runs"], uart["latest_run"], uart["median_ms"]) == (
        UART,
        2,
        "r_002",
        20,
    )


def test_a_500_case_suite_over_20_runs(lab, capsys):
    """The size the plan asks about: a Twister run of 500 cases, 20 runs."""
    paths = [f"suite_{i // 50}/case_{i:03d}" for i in range(500)]
    for n in range(20):
        lab.run(
            [
                (
                    "passed",
                    {p: ("failed" if (i + n) % 97 == 0 else "passed") for i, p in enumerate(paths)},
                )
            ]
        )
    t = time.monotonic()
    one = history(lab, paths[7])
    t_case = time.monotonic() - t
    t = time.monotonic()
    every = h.series_cases(lab.idx, CONFIG, lab.results, "suite", now=NOW)
    t_list = time.monotonic() - t
    assert len(one["series"][0]["rows"]) == 20 and len(every["series"][0]["cases"]) == 500
    with capsys.disabled():
        print(f"\n500 cases x 20 runs: case_history {t_case:.3f}s, series_cases {t_list:.3f}s")
    limit = 30 if os.environ.get("CI") else 10  # generous: shared runners
    assert t_case < limit and t_list < limit


def test_every_cases_rows_agree_with_one_cases_history(lab):
    lab.run([("passed", {BOOT: ("passed", 40, None), UART: "passed"})])
    lab.run([("failed", {BOOT: ("failed", 90, "assert 3 == 4"), UART: "passed"})])
    lab.run([("broken", {UART: "passed"})])
    (s,) = h.series_case_rows(lab.idx, CONFIG, lab.results, "suite", Window(), now=NOW)
    assert s["runs"] == 3 and [c["path"] for c in s["cases"]] == [BOOT, UART]
    for c in s["cases"]:
        (one,) = history(lab, c["path"])["series"]
        assert c["rows"] == one["rows"] and c["summary"] == one["summary"]
    assert [r["status"] for r in s["cases"][1]["rows"]] == ["broken", "passed", "passed"]
