"""A home full of synthetic runs for the report's overview: records in the results tree and the
index, as a real lab writes them, without running anything.

``fill(home, index, runs=200, jobs=50)`` writes that many runs of that many test jobs, spread
over two repos and a few refs, with failures, lab faults (diagnosed), retries, flaky verdicts,
emulated and imported runs, severity and owner labels, stations that went suspect or
quarantined, and two outages of the agent ``beelink`` (``agent_outage``), as a coordinator
restart makes them. Deterministic for a given ``seed``.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from sqlalchemy import insert

from hillab.home import Config, Home, RepoConfig
from hillab.records.index import Index
from hillab.records.models import DiagnosisRecord, RunRecord, TestRecord
from hillab.records.schema import station_event_t
from hillab.sched.state import SchedState
from hillab.sched.stations import StationInfo
from tests.helpers.records import Records, summary
from tests.helpers.records import iso as _iso

FW = "https://example.com/acme/fw.git"
APP = "https://example.com/acme/app.git"
CONFIG = Config(repos=[RepoConfig(url=FW), RepoConfig(url=APP)])
START = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
STATIONS = [f"bench/nrf52-{i}" for i in range(1, 5)] + ["bench/esp32c3-1", "bench/stm32-1"]
AGENT = "beelink"
AGENT_STATIONS = STATIONS[2:5]  # the stations beelink serves
LAB_CODES = ["flash_failed", "no_console", "usb_reset", "power_glitch"]
CODE_CODES = ["assert_failed", "timeout"]


def fill(home: Home, index: Index, runs: int = 200, jobs: int = 50, seed: int = 1) -> list[str]:
    """Write the runs; their ids, oldest first."""
    rnd = random.Random(seed)
    out = Records(home, index)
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
                out.record(rec)
                took += duration // 1000
            summaries.append(
                summary(
                    rec,
                    test_id=test,
                    key=f"test:{test}:hw",
                    variant_kind="emulated" if emulated_run else "hardware",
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
        out.run(run)
        ids.append(run_id)
    state = SchedState(index)
    for sid in STATIONS:
        state.save_station(sid, StationInfo(state="ready", health=0.9, jobs_seen=runs))
    state.save_station(STATIONS[0], StationInfo(state="quarantined", health=0.1))
    state.station_event(STATIONS[0], "fault->suspect", None, "flash_failed")
    state.station_event(STATIONS[0], "fault->quarantined", None, "flash_failed")
    state.station_event(STATIONS[1], "fault->suspect", None, "no_console")
    state.station_event(STATIONS[1], "canary_ok->ready", None, "")
    now = datetime.now(UTC)
    agent_outage(index, AGENT, AGENT_STATIONS, now - timedelta(hours=2))
    agent_outage(index, AGENT, AGENT_STATIONS, now - timedelta(minutes=30))
    return ids


def agent_outage(
    index: Index, agent: str, stations: list[str], at: datetime, *, legacy: bool = False
) -> None:
    """One outage of ``agent`` as the coordinator records it: each of its stations suspect
    (``agent_unreachable``), then ``agent_back``, then a canary returns each one. ``legacy``:
    as written before station events had a cause (only the detail says so)."""
    rows = []
    for k, sid in enumerate(stations):
        down, back, ok = (
            at + timedelta(milliseconds=k),
            at + timedelta(seconds=40 + k),
            at + timedelta(seconds=90 + k),
        )
        rows += [
            {
                "station_id": sid,
                "at": _iso(down),
                "kind": "station_diagnosis->suspect",
                "job_id": None,
                "detail": f"agent {agent} unreachable",
                "cause": None if legacy else "agent_unreachable",
                "agent": None if legacy else agent,
            },
            {
                "station_id": sid,
                "at": _iso(back),
                "kind": "agent_back",
                "job_id": None,
                "detail": f"agent {agent} reachable again",
                "cause": None,
                "agent": None if legacy else agent,
            },
            {
                "station_id": sid,
                "at": _iso(ok),
                "kind": "canary_pass->ready",
                "job_id": None,
                "detail": "canary ok",
                "cause": None,
                "agent": None,
            },
        ]
    with index.engine.begin() as c:
        c.execute(insert(station_event_t), rows)
