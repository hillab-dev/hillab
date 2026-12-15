"""The history and timeline queries (records/history.py, decision 0017 section 4), on both
index backends (the autouse fixture puts the index in PostgreSQL when CI asks)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert

from jigworks.home import Config, RepoConfig
from jigworks.records import history as h
from jigworks.records.history import HistoryError, HistoryView, Window
from jigworks.records.index import Index
from jigworks.records.models import (
    DiagnosisRecord,
    JobSummary,
    MeasurementRecord,
    PhaseRecord,
    RunRecord,
    TestRecord,
)
from jigworks.records.schema import station_event_t

ALPHA = "https://example.com/acme/alpha.git"
BETA = "https://example.com/acme/beta.git"
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
CONFIG = Config(repos=[RepoConfig(url=ALPHA), RepoConfig(url=BETA)])


def at(minutes: float) -> str:
    """A time ``minutes`` after 10:00 on Dec 10 (two hours before NOW)."""
    t = datetime(2026, 12, 10, 10, 0, tzinfo=UTC) + timedelta(minutes=minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Seed:
    """Runs and attempts written to an index, one test job per run unless told otherwise."""

    def __init__(self, idx: Index):
        self.idx = idx
        self.n = 0

    def run(
        self,
        repo: str | None,
        minute: float,
        jobs: list[dict],
        *,
        plan: str = "demo",
        outcome: str = "passed",
        ref: str = "main",
        event: str = "push",
    ) -> str:
        self.n += 1
        run_id = f"r_{self.n:03d}"
        summaries = []
        for i, j in enumerate(jobs):
            job_id = f"j_{self.n:03d}_{i}"
            tries = j.get("tries", [("passed", j.get("station"), 10_000)])
            summaries.append(
                JobSummary(
                    job_id=job_id,
                    key=f"test:{j.get('test', 'smoke')}:{j.get('variant', 'hw')}",
                    kind="test",
                    test_id=j.get("test", "smoke"),
                    variant=j.get("variant", "hw"),
                    variant_kind=j.get("variant_kind", "hardware"),
                    target=j.get("target", "b"),
                    station_id=tries[-1][1] if tries else None,
                    status=j.get("status") or tries[-1][0],
                    attempts=len(tries),
                    flaky=j.get("flaky", False),
                    reason=j.get("reason"),
                )
            )
            for n, (status, station, ms) in enumerate(tries, 1):
                self.idx.ingest_record(
                    TestRecord(
                        test_id=f"{plan}/{j.get('test', 'smoke')}",
                        job_id=job_id,
                        attempt=n,
                        run_id=run_id,
                        status=status,
                        started_at=at(minute + n),
                        duration_ms=ms,
                        variant=j.get("variant", "hw"),
                        target=j.get("target", "b"),
                        station_id=station,
                        environment=j.get("environment", {}),
                        diagnoses=[
                            DiagnosisRecord(code=c, kind="station") for c in j.get("codes", [])
                        ]
                        if status != "passed"
                        else [],
                        phases=[
                            PhaseRecord(
                                name="p",
                                measurements=[
                                    MeasurementRecord(name=k, value=v, unit="s", outcome="pass")
                                    for k, v in j.get("values", {}).items()
                                ],
                            )
                        ],
                    )
                )
        self.idx.upsert_run(
            RunRecord(
                run_id=run_id,
                project=plan,
                repo=repo,
                event=event,
                ref=ref,
                outcome=outcome,  # type: ignore[arg-type]
                commit="c" * 40,
                started_at=at(minute),
                jobs=summaries,
            )
        )
        return run_id


def event(idx: Index, sid: str, minute: float, kind: str, job_id: str | None = None, detail=""):
    with idx.engine.begin() as c:
        c.execute(
            insert(station_event_t).values(
                station_id=sid, at=at(minute), kind=kind, job_id=job_id, detail=detail
            )
        )


@pytest.fixture
def idx(index_location):
    return Index(index_location)


# ------------------------------------------------------------------ history
def test_series_split_by_project_when_two_repos_share_a_plan_name(idx):
    s = Seed(idx)
    s.run(ALPHA, 0, [{"station": "lab/a"}])
    s.run(BETA, 5, [{"tries": [("failed", "lab/b", 3000)]}], outcome="failed")
    s.run(ALPHA, 10, [{"station": "lab/a"}])
    got = h.test_history(idx, CONFIG, "smoke", now=NOW)
    assert got["found"] and [x["project"] for x in got["series"]] == ["alpha", "beta"]
    alpha, beta = got["series"]
    assert [r["run_id"] for r in alpha["rows"]] == ["r_003", "r_001"]  # newest first
    assert alpha["plan"] == beta["plan"] == "demo"
    assert (alpha["summary"]["passed"], beta["summary"]["failed"]) == (2, 1)
    # the plan-prefixed id names one plan's runs; the project filter one project's
    assert len(h.test_history(idx, CONFIG, "demo/smoke", now=NOW)["series"]) == 2
    assert h.test_history(idx, CONFIG, "other/smoke", now=NOW)["found"] is False
    only = h.test_history(idx, CONFIG, "smoke", Window(project="beta"), now=NOW)
    assert [x["project"] for x in only["series"]] == ["beta"]


def test_window_filters_limit_and_truncated(idx):
    s = Seed(idx)
    for i in range(6):
        s.run(
            ALPHA,
            i * 10,
            [{"station": "lab/a" if i % 2 else "lab/b"}],
            ref="main" if i < 4 else "dev",
        )
    s.run(ALPHA, 70, [{"station": "lab/a"}], event="manual")
    hist = lambda w: h.test_history(idx, CONFIG, "smoke", w, now=NOW)["series"][0]  # noqa: E731
    one = hist(Window(limit=3))
    assert [r["run_id"] for r in one["rows"]] == ["r_007", "r_006", "r_005"] and one["truncated"]
    assert not hist(Window(limit=7))["truncated"]
    assert [r["run_id"] for r in hist(Window(ref="dev"))["rows"]] == ["r_006", "r_005"]
    assert [r["run_id"] for r in hist(Window(event="manual"))["rows"]] == ["r_007"]
    assert {r["station"] for r in hist(Window(station="lab/b"))["rows"]} == {"lab/b"}
    assert len(hist(Window(lab="lab"))["rows"]) == 7
    assert h.test_history(idx, CONFIG, "smoke", Window(lab="else"), now=NOW)["series"] == []
    # since and until: ISO or an age before now (NOW is 12:00; run 5 started 10:40, run 4 10:30)
    assert [r["run_id"] for r in hist(Window(since="1h25m"))["rows"]] == ["r_007", "r_006", "r_005"]
    rows = hist(Window(since=at(10), until=at(30)))["rows"]
    assert [r["run_id"] for r in rows] == ["r_003", "r_002"]
    assert [r["run_id"] for r in hist(Window(run_ids=("r_001", "r_004")))["rows"]] == [
        "r_004",
        "r_001",
    ]
    # a visible test with nothing in the window: found, no series
    empty = h.test_history(idx, CONFIG, "smoke", Window(since="1m"), now=NOW)
    assert empty["found"] and empty["series"] == []
    assert hist(Window(limit=10_000))["rows"]  # capped at 500, not refused
    with pytest.raises(HistoryError):
        h.test_history(idx, CONFIG, "smoke", Window(since="yesterday"), now=NOW)
    with pytest.raises(HistoryError):
        h.test_history(idx, CONFIG, "smoke", Window(since="1h", until="2h"), now=NOW)


def test_summary_counts_with_emulated_apart(idx):
    s = Seed(idx)
    emu = {"place": {"kind": "container", "emulated": True}}
    s.run(ALPHA, 0, [{"station": "lab/a", "tries": [("passed", "lab/a", 10_000)]}])
    s.run(ALPHA, 5, [{"tries": [("broken", "lab/b", 1000), ("passed", "lab/a", 14_000)]}])
    s.run(ALPHA, 10, [{"tries": [("failed", "lab/a", 9000)], "flaky": True}], outcome="failed")
    s.run(ALPHA, 15, [{"tries": [("passed", None, 90_000)], "environment": emu}])
    s.run(ALPHA, 20, [{"status": "skipped", "tries": []}], outcome="incomplete")
    got = h.test_summary(idx, CONFIG, Window(since="1d"), now=NOW)
    (series,) = got["series"]
    sm = series["summary"]
    assert (sm["runs"], sm["passed"], sm["failed"], sm["broken"], sm["other"]) == (4, 2, 1, 0, 1)
    assert (sm["pass_rate"], sm["first_try"], sm["retried"], sm["flaky"]) == (0.6667, 1, 1, 1)
    assert sm["duration_ms"] == {"median": 12_000, "min": 10_000, "max": 14_000}
    by = {x["id"]: x for x in sm["stations"]}
    assert (by["lab/a"]["attempts"], by["lab/a"]["passed"], by["lab/b"]["broken"]) == (3, 2, 1)
    assert sm["emulated"]["runs"] == 1 and sm["emulated"]["duration_ms"]["max"] == 90_000
    assert series["latest"] == "skipped" and series["project"] == "alpha"
    assert got["runs"] == {"total": 5, "outcomes": {"failed": 1, "incomplete": 1, "passed": 3}}
    # the default window is the last 7 days: these runs are 2 hours old
    assert h.test_summary(idx, CONFIG, now=NOW + timedelta(days=8))["series"] == []


def test_failures_match_a_soak_tally(idx):
    """What the scratchpad soak scripts collected from run.json: every non-passing job of the
    soak's runs, with its reason, station, attempts and diagnoses."""
    s = Seed(idx)
    soak = [
        s.run(ALPHA, 0, [{"test": "ble"}, {"test": "ip", "station": "lab/b"}]),
        s.run(
            ALPHA,
            10,
            [
                {"test": "ble"},
                {
                    "test": "ip",
                    "tries": [("broken", "lab/b", 500), ("broken", "lab/a", 600)],
                    "reason": "station",
                    "codes": ["device_gone"],
                },
            ],
            outcome="incomplete",
        ),
        s.run(
            ALPHA,
            20,
            [{"test": "ble", "tries": [("failed", "lab/a", 800)], "reason": "assertion"}],
            outcome="failed",
        ),
    ]
    s.run(ALPHA, 30, [{"test": "ble", "tries": [("failed", "lab/a", 800)]}], outcome="failed")
    expected = []  # the tally a script made: (run, key, status, reason, station, attempts, codes)
    for run_id in soak:
        for j in idx.jobs(run_id):
            if j["status"] != "passed":
                codes = sorted({c for a in idx.attempts_of([j["id"]]) for c in a["codes"]})
                expected.append(
                    (
                        run_id,
                        j["key"],
                        j["status"],
                        j["reason"],
                        j["station_id"],
                        j["attempts"],
                        codes,
                    )
                )
    got = h.test_summary(idx, CONFIG, Window(run_ids=tuple(soak)), failures=True, now=NOW)
    tally = [
        (f["run_id"], f["key"], f["status"], f["reason"], f["station"], f["attempts"], f["codes"])
        for f in got["failures"]
    ]
    assert sorted(tally) == sorted(expected) and len(tally) == 2
    assert got["runs"]["outcomes"] == {"failed": 1, "incomplete": 1, "passed": 1}
    ip = next(f for f in got["failures"] if f["test"] == "ip")
    assert ip["stations"] == ["lab/b", "lab/a"] and ip["project"] == "alpha"


def test_failures_and_series_are_capped(idx, monkeypatch):
    monkeypatch.setattr(h, "MAX_FAILURES", 3)
    monkeypatch.setattr(h, "MAX_SERIES", 2)
    s = Seed(idx)
    for i in range(5):
        s.run(ALPHA, i, [{"test": f"t{i % 3}", "tries": [("failed", "lab/a", 100)]}])
    got = h.test_summary(idx, CONFIG, Window(since="1d"), failures=True, now=NOW)
    assert [f["run_id"] for f in got["failures"]] == ["r_005", "r_004", "r_003"]  # newest
    assert got["failures_truncated"] is True
    assert [x["test"] for x in got["series"]] == ["t0", "t1"] and got["truncated"] is True
    assert got["runs"]["total"] == 5  # the tally: every run in the window
    few = h.test_summary(
        idx, CONFIG, Window(since="1d", run_ids=("r_001",)), failures=True, now=NOW
    )
    assert few["failures_truncated"] is False and few["truncated"] is False
    assert "failures_truncated" not in h.test_summary(idx, CONFIG, Window(since="1d"), now=NOW)


def test_a_long_list_of_runs(idx):
    """A soak's run list past the databases' bound-parameter limits (SQLite 32766,
    PostgreSQL 65535): queried in chunks, the same answer as the runs alone."""
    s = Seed(idx)
    real = [
        s.run(ALPHA, 0, [{"station": "lab/a"}]),
        s.run(ALPHA, 5, [{"tries": [("failed", "lab/a", 100)]}], outcome="failed"),
        s.run(BETA, 10, [{"station": "lab/b"}]),
    ]
    s.run(ALPHA, 15, [{"station": "lab/a"}])  # not in the list
    many = (*real, *(f"r_x{i:05d}" for i in range(70_000)))
    w_real, w_many = Window(run_ids=tuple(real)), Window(run_ids=many)
    one = h.test_summary(idx, CONFIG, w_real, failures=True, now=NOW)
    assert one["runs"]["total"] == 3 and len(one["failures"]) == 1
    assert h.test_summary(idx, CONFIG, w_many, failures=True, now=NOW) == one
    hist = h.test_history(idx, CONFIG, "smoke", Window(run_ids=many, limit=1), now=NOW)
    assert hist == h.test_history(
        idx, CONFIG, "smoke", Window(run_ids=tuple(real), limit=1), now=NOW
    )
    assert [r["run_id"] for x in hist["series"] for r in x["rows"]] == ["r_002", "r_003"]
    span = {"since": at(0), "until": at(60)}
    tl = h.timeline_data(idx, Window(**span, run_ids=tuple(real)), now=NOW)
    assert len(tl["attempts"]) == 3
    assert h.timeline_data(idx, Window(**span, run_ids=many), now=NOW) == tl
    capped = h.timeline_data(idx, Window(**span, run_ids=many), max_attempts=2, now=NOW)
    assert capped["truncated"] and [b["run_id"] for b in capped["attempts"]] == ["r_002", "r_003"]


def test_measurements_cap_and_selection(idx):
    s = Seed(idx)
    values = {f"m{i:02d}": float(i) for i in range(25)}
    s.run(ALPHA, 0, [{"station": "lab/a", "values": values}])
    s.run(ALPHA, 5, [{"station": "lab/a", "values": {"m24": 1.5, "m23": 2.5}}])
    (series,) = h.test_history(idx, CONFIG, "smoke", now=NOW)["series"]
    names = [m["name"] for m in series["measurements"]]
    assert len(names) == 20 and names[:2] == ["p.m23", "p.m24"]  # the most frequent first
    assert series["measurements"][0]["unit"] == "s"
    newest, oldest = series["rows"]
    assert newest["values"] == {"p.m23": 2.5, "p.m24": 1.5} and len(oldest["values"]) == 20
    (picked,) = h.test_history(idx, CONFIG, "smoke", measurements=["p.m00"], now=NOW)["series"]
    assert [m["name"] for m in picked["measurements"]] == ["p.m00"]
    assert picked["rows"][1]["values"] == {"p.m00": 0.0} and picked["rows"][0]["values"] == {}


def test_only_the_final_attempts_numbers_count(idx):
    s = Seed(idx)
    s.run(
        ALPHA,
        0,
        [{"tries": [("broken", "lab/b", 10), ("passed", "lab/a", 20)], "values": {"v": 3}}],
    )
    (series,) = h.test_history(idx, CONFIG, "smoke", now=NOW)["series"]
    assert series["rows"][0]["values"] == {"p.v": 3.0}  # one value: the final attempt's


def test_times_with_an_offset_are_read_as_utc(idx):
    Seed(idx).run(ALPHA, 0, [{"station": "lab/a"}])
    ten = "2026-12-10T10:00:00.000Z"
    assert h.iso(h.parse_time("2026-12-10T12:00:00+02:00")) == ten
    assert h.parse_time("2h", NOW).tzinfo == UTC
    w = Window(since="2026-12-10T11:00:00+02:00", until="2026-12-10T12:00:00+02:00")
    want = ("2026-12-10T09:00:00.000Z", ten)
    got = h.test_history(idx, CONFIG, "smoke", w, now=NOW)
    assert (got["since"], got["until"]) == want
    got = h.test_summary(idx, CONFIG, w, now=NOW)
    assert (got["since"], got["until"]) == want
    got = h.timeline_data(idx, w, now=NOW)
    assert (got["since"], got["until"]) == want
    # an offset 12:30+02:00 is 10:30Z: after the run started (10:00Z), so it's out
    late = Window(since="2026-12-10T12:30:00+02:00", until="2026-12-10T13:00:00+02:00")
    assert h.test_history(idx, CONFIG, "smoke", late, now=NOW)["series"] == []


def test_a_lab_sees_a_job_by_its_final_station_in_history_and_timeline_alike(idx):
    """A lab's member sees another project's job when it ended on the lab's station (as the
    run routes do): whole on every lane it sees, in the timeline and in history; a try on a
    station it doesn't see keeps its place but not the station's name."""
    s = Seed(idx)
    s.run(BETA, 0, [{"tries": [("broken", "lab_a/s1", 1000), ("passed", "lab_b/s1", 1000)]}])
    s.run(BETA, 30, [{"tries": [("broken", "lab_b/s1", 1000), ("passed", "lab_a/s1", 1000)]}])
    s.run(BETA, 40, [{"tries": [("broken", "lab_c/s1", 1000), ("passed", "lab_a/s1", 1000)]}])
    scope = HistoryView(
        repos=frozenset({ALPHA}),
        job_stations=frozenset({"lab_a/s1"}),
        lanes=frozenset({"lab_a/s1", "lab_b/s1"}),  # lab_b: a public lab
    )
    tl = h.timeline_data(idx, Window(since=at(0), until=at(60)), scope, config=CONFIG, now=NOW)
    bars = [(b["lane"], b["status"], b.get("run_id")) for b in tl["attempts"]]
    assert bars == [
        ("lab_a/s1", "busy", None),  # r_001 ended on lab_b: not the lab's job
        ("lab_b/s1", "busy", None),
        ("lab_b/s1", "broken", "r_002"),  # r_002 ended on lab_a: whole on both lanes
        ("lab_a/s1", "passed", "r_002"),
        ("lab_a/s1", "passed", "r_003"),  # its lab_c try: a lane it doesn't see
    ]
    got = h.test_history(idx, CONFIG, "smoke", Window(), scope, now=NOW)
    rows = {r["run_id"]: r for x in got["series"] for r in x["rows"]}
    assert sorted(rows) == ["r_002", "r_003"]
    assert [t["station"] for t in rows["r_002"]["tries"]] == ["lab_b/s1", "lab_a/s1"]
    assert [t["station"] for t in rows["r_003"]["tries"]] == [None, "lab_a/s1"]
    assert rows["r_003"]["stations"] == ["lab_a/s1"] and rows["r_003"]["attempts"] == 2
    by = {x["id"] for x in got["series"][0]["summary"]["stations"]}
    assert by == {"lab_a/s1", "lab_b/s1"}
    # the summary's failures list too
    fails = h.test_summary(idx, CONFIG, Window(since="1d"), scope, failures=True, now=NOW)
    assert fails["failures"] == []
    # its own project's rows are whole
    assert h.test_history(idx, CONFIG, "smoke", Window(), HistoryView.ALL, now=NOW)["series"][0][
        "rows"
    ][0]["stations"] == ["lab_c/s1", "lab_a/s1"]


def test_a_scope_with_one_field_set_is_restricted(idx):
    s = Seed(idx)
    s.run(ALPHA, 0, [{"station": "lab/a"}])
    s.run(BETA, 5, [{"station": "lab/a"}])
    only_repos = HistoryView(repos=frozenset({ALPHA}))
    assert only_repos.restricted
    got = h.test_history(idx, CONFIG, "smoke", scope=only_repos, now=NOW)
    assert [x["project"] for x in got["series"]] == ["alpha"]  # no station: none through a lab
    only_stations = HistoryView(job_stations=frozenset({"lab/b"}))
    assert only_stations.restricted
    assert h.test_history(idx, CONFIG, "smoke", scope=only_stations, now=NOW)["found"] is False
    tl = h.timeline_data(idx, Window(since=at(0), until=at(30)), only_stations, now=NOW)
    assert {b["status"] for b in tl["attempts"]} == {"busy"}
    assert not HistoryView.ALL.restricted and not HistoryView(lanes=frozenset()).restricted


# ------------------------------------------------------------------ visibility
def test_scope_shows_projects_whole_and_lab_jobs(idx):
    s = Seed(idx)
    s.run(ALPHA, 0, [{"station": "lab/a"}])
    s.run(BETA, 5, [{"station": "lab/a"}])
    s.run(BETA, 10, [{"station": "other/x"}])
    viewer = HistoryView(
        repos=frozenset({ALPHA}), job_stations=frozenset(), lanes=frozenset({"lab/a"})
    )
    got = h.test_history(idx, CONFIG, "smoke", scope=viewer, now=NOW)
    assert [x["project"] for x in got["series"]] == ["alpha"]
    lab = HistoryView(
        repos=frozenset(), job_stations=frozenset({"lab/a"}), lanes=frozenset({"lab/a"})
    )
    got = h.test_history(idx, CONFIG, "smoke", scope=lab, now=NOW)
    assert sorted(r["run_id"] for x in got["series"] for r in x["rows"]) == ["r_001", "r_002"]
    nobody = HistoryView(repos=frozenset(), job_stations=frozenset(), lanes=frozenset())
    assert h.test_history(idx, CONFIG, "smoke", scope=nobody, now=NOW)["found"] is False
    assert h.test_summary(idx, CONFIG, scope=nobody, now=NOW)["series"] == []
    assert h.test_summary(idx, CONFIG, scope=nobody, now=NOW)["runs"]["total"] == 0


# ------------------------------------------------------------------ timeline
def bands(idx, sid: str, since: float, until: float) -> list[tuple]:
    got = h.timeline_data(idx, Window(since=at(since), until=at(until)), now=NOW)
    return [(b["state"], b["start"], b["end"]) for b in got["bands"] if b["lane"] == sid]


def test_bands_from_a_lease_and_its_reset(idx):
    event(idx, "lab/a", 1, "lease->leased", "j_1")
    event(idx, "lab/a", 5, "end_lease->resetting", "j_1")
    event(idx, "lab/a", 6, "reset_ok->ready", "j_1")
    assert bands(idx, "lab/a", 0, 10) == [
        ("leased", at(1), at(5)),
        ("resetting", at(5), at(6)),
    ]


def test_a_hold_then_the_lease_reused(idx):
    for kind, minute in (
        ("lease->leased", 1),
        ("end_lease->resetting", 3),
        ("reset_ok->ready", 3.5),
    ):
        event(idx, "lab/a", minute, kind, "j_1")
    event(idx, "lab/a", 3.5, "hold", "j_1", "held for run r's next job")
    event(idx, "lab/a", 4, "lease->leased", "j_2")
    event(idx, "lab/a", 6, "end_lease->resetting", "j_2")
    event(idx, "lab/a", 6.5, "reset_ok->ready", "j_2")
    got = bands(idx, "lab/a", 0, 10)
    assert ("held", at(3.5), at(4)) in got and ("leased", at(4), at(6)) in got
    tl = h.timeline_data(idx, Window(since=at(0), until=at(10)), now=NOW)
    (lane,) = tl["lanes"]
    assert lane["held_s"] == 30.0 and lane["busy_s"] == 4 * 60.0  # the two leases


def test_a_hold_that_ends_restores_the_known_good_image(idx):
    event(idx, "lab/a", 1, "lease->leased", "j_1")
    event(idx, "lab/a", 2, "end_lease->resetting", "j_1")
    event(idx, "lab/a", 2, "reset_ok->ready", "j_1")
    event(idx, "lab/a", 2, "hold", "j_1")
    event(idx, "lab/a", 3, "hold_end", "j_1")
    event(idx, "lab/a", 4, "known_good", None, "ok")
    got = bands(idx, "lab/a", 0, 10)
    assert ("held", at(2), at(3)) in got and ("restoring", at(3), at(4)) in got
    # a window starting inside the hold: the hold before it is in force
    assert bands(idx, "lab/a", 2.5, 10) == [("held", at(2.5), at(3)), ("restoring", at(3), at(4))]


def test_a_quarantine_spanning_the_window_start(idx):
    event(idx, "lab/a", -600, "canary_fail->suspect", detail="no banner")
    event(idx, "lab/a", -500, "canary_fail->quarantined", detail="no banner twice")
    event(idx, "lab/b", -300, "drain->drained", detail="moving desks")
    event(idx, "lab/b", 5, "undrain->ready")
    tl = h.timeline_data(idx, Window(since=at(0), until=at(10)), now=NOW)
    got = [(b["lane"], b["state"], b["start"], b["end"], b.get("detail")) for b in tl["bands"]]
    assert ("lab/a", "quarantined", at(0), at(10), "no banner twice") in got
    assert ("lab/b", "drained", at(0), at(5), "moving desks") in got and len(got) == 2


def test_a_restoring_band_that_started_before_the_window(idx):
    event(idx, "lab/a", 50, "release->ready")
    event(idx, "lab/a", 55, "restore")
    event(idx, "lab/a", 70, "known_good", None, "ok")
    assert bands(idx, "lab/a", 60, 100) == [("restoring", at(60), at(70))]


def test_an_old_hold_before_a_state_change_is_not_in_force(idx):
    event(idx, "lab/a", -60, "hold")
    event(idx, "lab/a", -30, "lease->leased", "lease:alice")
    got = h.timeline_data(idx, Window(since=at(0), until=at(10)), now=NOW)
    assert [(b["state"], b.get("by")) for b in got["bands"]] == [("leased", "alice")]
    # a person's lease is busy time with no attempt
    assert got["lanes"][0]["busy_s"] == 600.0 and got["lanes"][0]["attempts"] == 0


def test_timeline_bars_lanes_and_redaction(idx):
    s = Seed(idx)
    s.run(ALPHA, 0, [{"station": "lab/a"}])
    s.run(BETA, 2, [{"station": "lab/a"}, {"station": "lab/b", "test": "ip"}])
    s.run(
        BETA, 4, [{"tries": [("passed", None, 5000)], "variant_kind": "emulated", "variant": "emu"}]
    )
    whole = h.timeline_data(idx, Window(since=at(0), until=at(30)), config=CONFIG, now=NOW)
    assert [lane["name"] for lane in whole["lanes"]] == ["lab/a", "lab/b", "emulated"]
    assert {b["project"] for b in whole["attempts"]} == {"alpha", "beta"}
    viewer = HistoryView(
        repos=frozenset({ALPHA}), job_stations=frozenset(), lanes=frozenset({"lab/a"})
    )
    seen = h.timeline_data(idx, Window(since=at(0), until=at(30)), viewer, config=CONFIG, now=NOW)
    assert [lane["name"] for lane in seen["lanes"]] == ["lab/a"]
    mine, theirs = seen["attempts"]
    assert mine["project"] == "alpha" and theirs == {
        "lane": "lab/a",
        "start": at(3),
        "end": (
            datetime.fromisoformat(at(3).replace("Z", "+00:00")) + timedelta(seconds=10)
        ).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
        + "Z",
        "status": "busy",
    }
    assert seen["lanes"][0]["busy_s"] == 20.0
    # filters: a project's attempts, a lab's or a station's lanes
    beta = h.timeline_data(
        idx, Window(since=at(0), until=at(30), project="beta"), config=CONFIG, now=NOW
    )
    assert {b["project"] for b in beta["attempts"]} == {"beta"}
    one = h.timeline_data(idx, Window(since=at(0), until=at(30), station="lab/b"), now=NOW)
    assert [lane["name"] for lane in one["lanes"]] == ["lab/b"]


def test_timeline_project_filter_does_not_label_redacted_bars(idx):
    """A caller who can't read beta asks for beta's timeline: the same answer as a project
    with no runs, not beta's busy bars, count and stations (M5 review, stream H)."""
    s = Seed(idx)
    s.run(ALPHA, 0, [{"station": "lab_a/s1"}])
    s.run(BETA, 20, [{"station": "lab_a/s1"}])
    s.run(BETA, 25, [{"station": "lab_a/s2"}])
    event(idx, "lab_a/s1", 21, "lease->leased", "j_002_0")
    event(idx, "lab_a/s2", 26, "lease->leased", "j_003_0")
    scope = HistoryView(
        repos=frozenset({ALPHA}),
        job_stations=frozenset(),
        lanes=frozenset({"lab_a/s1", "lab_a/s2"}),
    )
    window = Window(since=at(0), until=at(60))
    got = h.timeline_data(
        idx, Window(**{**window.__dict__, "project": "beta"}), scope, config=CONFIG, now=NOW
    )
    nothing = h.timeline_data(
        idx, Window(**{**window.__dict__, "project": "nobody"}), scope, config=CONFIG, now=NOW
    )
    assert got == nothing
    assert got["attempts"] == [] and got["lanes"] == [] and got["bands"] == []
    # the runs of beta, named: the same
    runs = h.timeline_data(
        idx,
        Window(**{**window.__dict__, "run_ids": ("r_002", "r_003")}),
        scope,
        config=CONFIG,
        now=NOW,
    )
    assert runs["attempts"] == [] and runs["lanes"] == []
    # unfiltered, the redacted bars are still there (the lanes' use)
    whole = h.timeline_data(idx, window, scope, config=CONFIG, now=NOW)
    assert [b["status"] for b in whole["attempts"]] == ["passed", "busy", "busy"]
    # a lab's member sees beta's job on its lab's station whole, under the filter too
    lab = HistoryView(
        repos=frozenset(),
        job_stations=frozenset({"lab_a/s1"}),
        lanes=frozenset({"lab_a/s1", "lab_a/s2"}),
    )
    mine = h.timeline_data(
        idx, Window(**{**window.__dict__, "project": "beta"}), lab, config=CONFIG, now=NOW
    )
    assert [(b["lane"], b["status"]) for b in mine["attempts"]] == [("lab_a/s1", "passed")]
    assert [lane["name"] for lane in mine["lanes"]] == ["lab_a/s1"]


def test_an_attempt_that_started_before_the_window(idx):
    s = Seed(idx)
    s.run(ALPHA, 0, [{"tries": [("passed", "lab/a", 30 * 60_000)]}])  # 10:01 to 10:31
    s.run(ALPHA, 0, [{"tries": [("passed", "lab/b", 60_000)]}])  # 10:01 to 10:02: before
    s.run(ALPHA, 40, [{"tries": [("passed", "lab/a", 30 * 60_000)]}])  # 10:41 to 11:11
    got = h.timeline_data(idx, Window(since=at(10), until=at(50)), config=CONFIG, now=NOW)
    assert [(b["lane"], b["start"], b["end"]) for b in got["attempts"]] == [
        ("lab/a", at(10), at(31)),  # clipped to the window
        ("lab/a", at(41), at(50)),
    ]
    assert got["attempts"][0]["duration_ms"] == 30 * 60_000  # the attempt's own
    (lane,) = got["lanes"]
    assert (lane["name"], lane["attempts"], lane["busy_s"]) == ("lab/a", 2, (21 + 9) * 60.0)
    # an attempt that started more than a day before the window isn't looked for
    s.run(ALPHA, -60 - 26 * 60, [{"tries": [("passed", "lab/c", 30 * 3600_000)]}])
    late = h.timeline_data(idx, Window(since=at(-60), until=at(-30)), now=NOW)
    assert late["attempts"] == []


def test_timeline_window_limits(idx):
    with pytest.raises(HistoryError):
        h.timeline_data(idx, Window(since="8d"), now=NOW)
    with pytest.raises(HistoryError):
        h.timeline_data(idx, Window(since=at(5), until=at(1)), now=NOW)
    got = h.timeline_data(idx, now=NOW)
    assert got["span_s"] == 24 * 3600 and got["until"] == "2026-12-10T12:00:00.000Z"


def test_timeline_keeps_the_newest_attempts_past_its_cap(idx):
    s = Seed(idx)
    for i in range(6):
        s.run(ALPHA, i, [{"station": "lab/a"}])
    got = h.timeline_data(idx, Window(since=at(0), until=at(30)), max_attempts=4, now=NOW)
    assert got["truncated"] and len(got["attempts"]) == 4
    assert got["attempts"][-1]["run_id"] == "r_006" and got["attempts"][0]["run_id"] == "r_003"


def test_rebuild_keeps_the_new_event_kinds(tmp_path, index_location):
    """``Index.rebuild`` from a results tree whose history.jsonl has the new kinds gives the
    same timeline as the live index."""
    live = Index(index_location)
    entries = [
        ("lease", "ready", "leased", 1),
        ("end_lease", "leased", "resetting", 2),
        ("reset_ok", "resetting", "ready", 3),
        ("hold", "ready", "ready", 3),
        ("hold_end", "ready", "ready", 4),
        ("known_good", "ready", "ready", 5),
    ]
    d = tmp_path / "results" / "stations" / "lab__a"
    d.mkdir(parents=True)
    lines = []
    for k, frm, to, minute in entries:
        e = {"at": at(minute), "kind": k, "from": frm, "to": to, "job_id": "j_1", "detail": ""}
        lines.append(json.dumps(e))
        event(live, "lab/a", minute, k if frm == to else f"{k}->{to}", "j_1")
    (d / "history.jsonl").write_text("\n".join(lines) + "\n")
    window = Window(since=at(0), until=at(10))
    before = h.timeline_data(live, window, now=NOW)
    live.engine.dispose()
    rebuilt = Index.rebuild(index_location, tmp_path / "results")
    after = h.timeline_data(rebuilt, window, now=NOW)
    assert before == after
    assert [b["state"] for b in after["bands"]] == ["leased", "resetting", "held", "restoring"]


@pytest.mark.skipif(not os.environ.get("JIGWORKS_PERF"), reason="set JIGWORKS_PERF=1")
def test_history_over_many_runs_is_quick(idx):
    """Optional (``JIGWORKS_PERF=1``): a busy test's 2000 runs."""
    import time

    s = Seed(idx)
    for i in range(2000):
        s.run(
            ALPHA if i % 2 else BETA, i, [{"station": "lab/a"}, {"test": "ip", "station": "lab/b"}]
        )
    t = time.monotonic()
    h.test_history(idx, CONFIG, "smoke", now=NOW + timedelta(days=2))
    h.test_summary(idx, CONFIG, Window(since="30d"), now=NOW + timedelta(days=2))
    assert time.monotonic() - t < 10
