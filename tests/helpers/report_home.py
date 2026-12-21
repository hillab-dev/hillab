"""A synthetic results home for the report's Tests page: projects, plans, tests, variants and
targets with a history each, some failing, broken, flaky, muted or imported, written straight
to the results tree and the index (no engine, no lab). Big enough to measure a page with a
thousand series, small enough by default for a unit test."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from hillab.home import Config, Home, RepoConfig
from hillab.records.index import Index
from hillab.records.models import JobSummary, RunRecord, TestRecord
from hillab.records.writer import ResultsTree

START = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
OWNERS = ("ana", "bo", "chen", "dee")
SEVERITIES = ("critical", "normal", "minor")


def at(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


@dataclass
class Shape:
    """How many of each: series = projects * plans * tests * variants * targets."""

    projects: tuple[str, ...] = ("firmware", "sensor-hub")
    plans: int = 2
    tests: int = 4
    variants: tuple[str, ...] = ("hw", "qemu")
    targets: tuple[str, ...] = ("nrf52840dk", "esp32c3")
    runs: int = 6  # history depth written per plan
    imported_project: str | None = "ci-import"  # one project whose runs came from JUnit
    seed: int = 7
    overrides: dict[tuple[str, str, str, str, str], str] = field(default_factory=dict)


def repo(project: str) -> str:
    return f"https://example.com/acme/{project}.git"


def config_for(shape: Shape) -> Config:
    names = [*shape.projects, *([shape.imported_project] if shape.imported_project else [])]
    return Config(repos=[RepoConfig(url=repo(p)) for p in names])


def fill(
    home: Home, shape: Shape | None = None
) -> dict[tuple[str, str, str, str, str], dict[str, Any]]:
    """Write the runs; returns what was written, by series key
    ``(project, plan, test, variant, target)``: its latest status, flaky, muted, owner,
    severity and imported."""
    shape = shape or Shape()
    rnd = random.Random(shape.seed)
    tree = ResultsTree(home.results)
    index = Index(home.index_location)
    truth: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    projects = [(p, False) for p in shape.projects]
    if shape.imported_project:
        projects.append((shape.imported_project, True))
    n = 0
    for pi, (project, imported) in enumerate(projects):
        for li in range(shape.plans):
            plan = f"{project}-{'smoke' if li == 0 else f'nightly{li}'}"
            # each series' character: mostly passing, some failing now, some flaky, some broken
            series = {}
            for ti in range(shape.tests):
                for variant in ("junit",) if imported else shape.variants:
                    for target in shape.targets:
                        name = ["boot", "uart", "ble", "flash", "ota", "sleep", "adc"][ti % 7]
                        # a series is (project, test, variant, target): a test id is the
                        # plan's own, so each plan's tests are named apart
                        test = f"{name}_{li}{ti:02d}"
                        key = (project, plan, test, variant, target)
                        roll = rnd.random()
                        kind = shape.overrides.get(key) or (
                            "failing"
                            if roll < 0.08
                            else "broken"
                            if roll < 0.13
                            else "flaky"
                            if roll < 0.2
                            else "passing"
                        )
                        series[key] = {
                            "kind": kind,
                            "owner": OWNERS[(ti + pi) % len(OWNERS)] if ti % 3 else None,
                            "severity": SEVERITIES[ti % len(SEVERITIES)] if ti % 2 == 0 else None,
                            "muted": "known issue #12"
                            if kind == "failing" and ti % 5 == 1
                            else None,
                        }
            for k in range(shape.runs):
                n += 1
                run_id = f"01JTEST{pi:02d}{li:02d}{k:04d}{n:08d}"
                started = START + timedelta(hours=n)
                jobs = []
                for ji, (key, s) in enumerate(series.items()):
                    _, _, test, variant, target = key
                    last = k == shape.runs - 1
                    status = "passed"
                    flaky = False
                    if s["kind"] == "failing" and (last or k % 3 == 2):
                        status = "failed"
                    elif s["kind"] == "broken" and (last or k == 1):
                        status = "broken"
                    elif s["kind"] == "flaky" and k % 2 == 1:
                        status, flaky = ("failed", False) if k == 1 else ("passed", True)
                    if not last and rnd.random() < 0.03:
                        status = "skipped"
                    job_id = f"{run_id}-j{ji:04d}"
                    labels = {x: s[x] for x in ("owner", "severity") if s[x]}
                    rec = TestRecord(
                        test_id=f"{plan}/{test}",
                        job_id=job_id,
                        attempt=1,
                        run_id=run_id,
                        status=status,  # type: ignore[arg-type]
                        started_at=at(started + timedelta(seconds=ji)),
                        duration_ms=1000 + 37 * ji,
                        variant=variant,
                        target=target,
                        station_id=None if imported else f"lab/{target}-1",
                        labels=labels,
                    )
                    tree.write_record(rec)
                    index.ingest_record(rec)
                    jobs.append(
                        JobSummary(
                            job_id=job_id,
                            key=f"test:{test}:{variant}@{target}",
                            kind="test",
                            test_id=test,
                            variant=variant,
                            variant_kind="imported" if imported else "hardware",
                            target=target,
                            station_id=rec.station_id,
                            status=status,  # type: ignore[arg-type]
                            attempts=1,
                            flaky=flaky,
                            muted=s["muted"] if status == "failed" else None,
                        )
                    )
                    if last:
                        truth[key] = {
                            "latest": status,
                            "imported": imported,
                            **{x: s[x] for x in ("owner", "severity", "muted")},
                            "kind": s["kind"],
                        }
                run = RunRecord(
                    run_id=run_id,
                    project=plan,
                    repo=repo(project),
                    commit=f"{n:040x}",
                    ref="main",
                    event="push",
                    trigger="import" if imported else "poller",
                    outcome="passed",
                    started_at=at(started),
                    finished_at=at(started + timedelta(minutes=5)),
                    jobs=jobs,
                )
                tree.write_run(run)
                index.upsert_run(run)
    return truth
