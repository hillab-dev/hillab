"""A home full of synthetic runs for the report's overview: records in the results tree and the
index, as a real lab writes them, without running anything.

``fill(home, index, runs=200, jobs=50)`` writes that many runs of that many test jobs, spread
over two repos and a few refs, with failures, lab faults (diagnosed), retries, flaky verdicts,
emulated and imported runs, severity and owner labels, and stations that went suspect or
quarantined. Deterministic for a given ``seed``.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from hillab.home import Config, Home, RepoConfig
from hillab.records.index import Index
from hillab.records.models import DiagnosisRecord, JobSummary, RunRecord, TestRecord
from hillab.records.writer import ResultsTree
from hillab.sched.state import SchedState
from hillab.sched.stations import StationInfo

FW = "https://example.com/acme/fw.git"
APP = "https://example.com/acme/app.git"
CONFIG = Config(repos=[RepoConfig(url=FW), RepoConfig(url=APP)])
START = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
STATIONS = [f"bench/nrf52-{i}" for i in range(1, 5)] + ["bench/esp32c3-1", "bench/stm32-1"]
LAB_CODES = ["flash_failed", "no_console", "usb_reset", "power_glitch"]
CODE_CODES = ["assert_failed", "timeout"]


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def fill(home: Home, index: Index, runs: int = 200, jobs: int = 50, seed: int = 1) -> list[str]:
    """Write the runs; their ids, oldest first."""
    rnd = random.Random(seed)
    tree = ResultsTree(home.results)
    ids = []
    flaky_tests = {f"t{k:02d}" for k in range(3)}
    for n in range(runs):
        started = START + timedelta(minutes=37 * n)
        run_id = f"r_{n:05d}"
        imported = n % 25 == 24
        emulated_run = n % 10 == 5
        repo = APP if n % 4 == 3 else FW
        ref = "main" if n % 3 else f"refs/heads/pr-{n % 7}"
        summaries = []
        took = 0
        for k in range(jobs):
            test = f"t{k:02d}"
            job_id = f"j_{n:05d}_{k:02d}"
            roll = rnd.random()
            status = "passed"
            codes: list[DiagnosisRecord] = []
            if k == 7 and n > runs - 3:  # passed until the last runs: newly failing
                status = "failed"
                codes = [DiagnosisRecord(code="assert_failed", kind="code")]
            elif roll < 0.04:
                status = "failed"
                codes = [DiagnosisRecord(code=rnd.choice(CODE_CODES), kind="code")]
            elif roll < 0.09 and not imported:
                status = "broken"
                codes = [DiagnosisRecord(code=rnd.choice(LAB_CODES), kind="station")]
            elif roll < 0.11:
                status = "skipped"
            tries = 2 if status == "broken" or (test in flaky_tests and roll < 0.3) else 1
            flaky = test in flaky_tests and tries == 2 and status == "passed"
            station = None if imported or emulated_run else STATIONS[k % len(STATIONS)]
            duration = int(abs(rnd.gauss(20_000 + 900 * k, 4_000)))
            for a in range(1, tries + 1):
                last = a == tries
                rec = TestRecord(
                    test_id=f"fw/{test}",
                    job_id=job_id,
                    attempt=a,
                    run_id=run_id,
                    variant="hw",
                    target="nrf52840dk",
                    station_id=station,
                    status=status if last else ("broken" if status == "broken" else "failed"),  # type: ignore[arg-type]
                    flaky=flaky and last,
                    retried_pass=flaky and last,
                    started_at=_iso(started + timedelta(seconds=took)),
                    duration_ms=duration,
                    diagnoses=codes if last else [],
                    labels={"owner": ["radio", "power", "boot"][k % 3]}
                    | ({"severity": ["critical", "major", "minor"][k % 3]} if k % 2 else {}),
                    environment={"place": {"emulated": True}} if emulated_run else {},
                )
                tree.write_record(rec)
                index.ingest_record(rec)
                took += duration // 1000
            summaries.append(
                JobSummary(
                    job_id=job_id,
                    key=f"test:{test}:hw",
                    kind="test",
                    test_id=test,
                    variant="hw",
                    variant_kind="emulated" if emulated_run else "hardware",
                    target="nrf52840dk",
                    station_id=station,
                    status=status,  # type: ignore[arg-type]
                    attempts=tries,
                    flaky=flaky,
                    retried_pass=flaky,
                    diagnoses=[c.code for c in codes],
                )
            )
        failed = any(j.status == "failed" for j in summaries)
        broken = any(j.status == "broken" for j in summaries)
        run = RunRecord(
            run_id=run_id,
            project="fw",
            repo=repo,
            commit=f"{n:040x}",
            ref=ref,
            event="push" if ref == "main" else "pull_request",
            trigger="import" if imported else "poller",
            outcome="failed" if failed else ("incomplete" if broken else "passed"),
            started_at=_iso(started),
            finished_at=_iso(started + timedelta(seconds=took // 3 + 60)),
            jobs=summaries,
        )
        tree.write_run(run)
        index.upsert_run(run)
        ids.append(run_id)
    state = SchedState(index)
    for sid in STATIONS:
        state.save_station(sid, StationInfo(state="ready", health=0.9, jobs_seen=runs))
    state.save_station(STATIONS[0], StationInfo(state="quarantined", health=0.1))
    state.station_event(STATIONS[0], "fault->suspect", None, "flash_failed")
    state.station_event(STATIONS[0], "fault->quarantined", None, "flash_failed")
    state.station_event(STATIONS[1], "fault->suspect", None, "no_console")
    state.station_event(STATIONS[1], "canary_ok->ready", None, "")
    return ids
