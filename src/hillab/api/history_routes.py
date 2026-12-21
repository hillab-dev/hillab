"""The per-test history and the station timeline over HTTP: GET /tests,
GET /tests/{test_id}/history, GET /timeline (decision 0017, section 4).

Every route reads through ``records/history.py`` with the caller's :class:`HistoryView`: its projects'
runs whole, other projects' jobs that ran on its labs' stations, and the use of the stations it
sees (another project's attempt there is a redacted ``busy`` bar). Admins and the Unix socket
see everything."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from hillab import policy
from hillab.api import visibility
from hillab.principal import Principal
from hillab.records import history
from hillab.records.history import HistoryError, HistoryView, Window
from hillab.records.writer import ResultsTree


# ------------------------------------------------------------------ response models
class StationFigures(BaseModel):
    id: str
    attempts: int
    passed: int
    failed: int
    broken: int
    median_ms: float | None = Field(None, description="Median duration of its passing attempts")


class Durations(BaseModel):
    median: float
    min: float
    max: float


class FlakyCase(BaseModel):
    case: str = Field(description="The case's path in the test's results tree")
    flaky: int = Field(description="Runs that found it flaky")


class Figures(BaseModel):
    runs: int = Field(description="Jobs counted (one per run)")
    passed: int
    failed: int
    broken: int
    other: int = Field(description="Not decided: skipped, waiting or running")
    pass_rate: float | None = Field(None, description="passed / (passed + failed), 0 to 1")
    first_try: int = Field(description="Passed on their first attempt")
    retried: int = Field(description="Took more than one attempt")
    flaky: int = Field(
        description="Stored flaky (decision 0024): passed and failed on the same commit within "
        "the plan's window"
    )
    flaky_rate: float | None = Field(None, description="flaky / (passed + failed), 0 to 1")
    retried_pass: int = Field(0, description="Passed only on a retry within the job")
    muted: int = Field(0, description="Failures a plan known_issues: entry muted")
    flaky_cases: list[FlakyCase] = Field(
        default_factory=list, description="Cases stored flaky, the most often first"
    )
    duration_ms: Durations | None = Field(None, description="Of the passing jobs' final attempts")
    stations: list[StationFigures]


class Summary(Figures):
    emulated: Figures | None = Field(
        None, description="Runs under emulation, kept out of the figures above (decision 0009)"
    )


class Try(BaseModel):
    n: int
    status: str | None
    station: str | None
    started_at: str | None
    duration_ms: int | None
    emulated: bool
    codes: list[str] = Field(description="Diagnosis codes")


class HistoryRow(BaseModel):
    run_id: str
    job_id: str
    key: str | None
    started_at: str | None = Field(description="The run's start")
    commit: str | None
    ref: str | None
    event: str | None
    plan: str | None = Field(description="The plan's name in that run")
    status: str | None
    reason: str | None
    attempts: int
    flaky: bool
    retried_pass: bool = False
    flaky_cases: list[str] = Field(default_factory=list)
    muted: str | None = Field(None, description="The known issue that muted its failure")
    artifact: str | None
    station: str | None = Field(description="Where its final attempt ran")
    stations: list[str]
    duration_ms: int | None = Field(description="Its final attempt's")
    codes: list[str]
    emulated: bool
    tries: list[Try]
    values: dict[str, float] = Field(
        description="The final attempt's numeric measurements, by phase.name"
    )


class MeasurementName(BaseModel):
    name: str = Field(description="phase.name")
    unit: str | None
    display_unit: str | None


class HistorySeries(BaseModel):
    project: str | None = Field(description="The policy project (from the run's repo)")
    test: str | None
    plan: str | None
    variant: str | None
    target: str | None
    truncated: bool = Field(description="More rows than the limit")
    measurements: list[MeasurementName]
    summary: Summary
    rows: list[HistoryRow] = Field(description="Newest first")


class HistoryOut(BaseModel):
    test: str
    plan: str | None
    since: str | None
    until: str | None
    truncated: bool = Field(False, description="More than 500 series: the first 500 are shown")
    series: list[HistorySeries]


class CaseTry(BaseModel):
    n: int
    status: str | None = Field(description="The case's in this attempt; None: not recorded")
    attempt_status: str | None = Field(description="The attempt's")
    station: str | None
    started_at: str | None
    duration_ms: int | None = Field(description="The case's")
    emulated: bool


class CaseRow(BaseModel):
    run_id: str
    job_id: str
    key: str | None
    started_at: str | None = Field(description="The run's start")
    commit: str | None
    ref: str | None
    event: str | None
    plan: str | None = Field(description="The plan's name in that run")
    status: str = Field(
        description="The case's in the final attempt; broken in an attempt the lab broke"
    )
    recorded: str = Field(description="The case's status as its runner recorded it")
    job_status: str | None = Field(description="The job's")
    attempts: int
    flaky: bool = Field(description="The job's record found this case flaky")
    retried_pass: bool = Field(description="Passed after an earlier attempt failed it")
    station: str | None = Field(description="Where its final attempt ran")
    stations: list[str]
    duration_ms: int | None = Field(description="The case's, in the final attempt")
    message: str | None = Field(description="The case's message, in the final attempt")
    codes: list[str] = Field(description="The job's diagnosis codes")
    emulated: bool
    tries: list[CaseTry]


class CaseSeries(BaseModel):
    project: str | None = Field(description="The policy project (from the run's repo)")
    test: str | None
    plan: str | None
    variant: str | None
    target: str | None
    case: str = Field(description="The case's path")
    truncated: bool = Field(description="More jobs than the limit")
    absent: int = Field(description="Jobs read whose final attempt didn't record the case")
    summary: Summary
    rows: list[CaseRow] = Field(description="Newest first")


class CaseHistoryOut(BaseModel):
    test: str
    plan: str | None
    case: str = Field(
        description="The case's path, or the name given if it matched none or several"
    )
    candidates: list[str] | None = Field(
        None, description="When the name matched no path or several: up to 20 that match it"
    )
    since: str | None
    until: str | None
    truncated: bool = Field(False, description="More than 500 series: the first 500 are shown")
    series: list[CaseSeries]


class SummarySeries(BaseModel):
    project: str | None
    test: str | None
    plan: str | None
    variant: str | None
    target: str | None
    truncated: bool
    latest: str | None = Field(description="The newest job's status")
    latest_run: str | None
    summary: Summary


class RunTally(BaseModel):
    total: int
    outcomes: dict[str, int]


class Failure(BaseModel):
    run_id: str
    job_id: str
    key: str | None
    project: str | None
    test: str | None
    variant: str | None
    target: str | None
    started_at: str | None
    status: str | None
    reason: str | None
    station: str | None
    stations: list[str]
    attempts: int
    codes: list[str]
    emulated: bool


class SummaryOut(BaseModel):
    since: str | None
    until: str | None
    runs: RunTally = Field(description="Every run in the window, by outcome")
    truncated: bool = Field(False, description="More than 500 series: the first 500 are shown")
    series: list[SummarySeries]
    failures: list[Failure] | None = Field(
        None, description="With failures=true: the newest 1000 jobs that didn't pass"
    )
    failures_truncated: bool | None = Field(None, description="More than 1000 failures")


class Lane(BaseModel):
    name: str = Field(description="A station, or builds, host, emulated")
    station: bool
    attempts: int
    busy_s: float = Field(description="Seconds with an attempt or a lease on it")
    held_s: float = Field(description="Seconds held for a run's next job (lease reuse)")


class Bar(BaseModel):
    lane: str
    start: str
    end: str
    status: str = Field(description="The attempt's; busy: another project's (nothing else shown)")
    run_id: str | None = None
    job_id: str | None = None
    attempt: int | None = None
    project: str | None = None
    plan: str | None = None
    test: str | None = None
    build: str | None = None
    kind: str | None = None
    variant: str | None = None
    target: str | None = None
    duration_ms: int | None = None
    emulated: bool | None = None


class Band(BaseModel):
    lane: str
    state: str = Field(
        description="leased, resetting, suspect, quarantined, drained, held or restoring"
    )
    start: str
    end: str
    by: str | None = Field(None, description="A person's lease: who")
    detail: str | None = Field(None, description="Why (suspect, quarantined, drained)")


class TimelineOut(BaseModel):
    since: str
    until: str
    span_s: float
    truncated: bool = Field(description="More than 5000 attempts: the newest are shown")
    lanes: list[Lane]
    attempts: list[Bar] = Field(description="Oldest first")
    bands: list[Band]


# ------------------------------------------------------------------ scope
def scope_for(daemon: Any, principal: Principal) -> HistoryView:
    """What ``principal`` sees, as the queries take it (decisions 0014, 0016)."""
    if not policy.restricted(principal):
        return HistoryView.ALL
    index, config = daemon.index, daemon.config
    repos = frozenset(
        r
        for r in [*index.distinct_repos(), None]
        if policy.may(principal, "read", project=config.project_of(r))
    )
    stations = set(index.distinct_stations())
    book = getattr(daemon, "stations", None)
    if book is not None:
        stations |= set(book.info)
    return HistoryView(
        repos=repos,
        job_stations=frozenset(
            s for s in stations if visibility.sees_job_on_station(daemon, principal, s)
        ),
        lanes=frozenset(s for s in stations if visibility.sees_station(daemon, principal, s)),
    )


def _window(**kw: Any) -> Window:
    runs = kw.pop("run_ids", None)
    if runs and len(runs) > history.MAX_RUN_IDS:
        raise HTTPException(
            400, f"too many runs ({len(runs)}, at most {history.MAX_RUN_IDS}): narrow the list"
        )
    return Window(**kw, run_ids=tuple(runs) if runs else None)


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    r = APIRouter()
    read = Depends(need("read"))

    @r.get("/tests", response_model=SummaryOut, response_model_exclude_unset=True)
    def tests(
        since: str | None = Query(None, description="ISO time or age (24h, 7d); default 7d"),
        until: str | None = None,
        ref: str | None = None,
        event: str | None = None,
        project: str | None = Query(None, description="A policy project"),
        lab: str | None = None,
        station: str | None = None,
        run: Annotated[
            list[str] | None, Query(description="Only these runs (repeat it; at most 1000)")
        ] = None,
        limit: int = Query(history.DEFAULT_LIMIT, ge=1, le=history.MAX_LIMIT),
        failures: bool = Query(False, description="Add every job that didn't pass"),
        token: Principal = read,
    ) -> dict[str, Any]:
        """Every test's results over a window, a series per (project, test, variant, target):
        runs, passed, failed, broken, pass rate, first-try passes, retries, flaky, durations
        and per-station counts (emulated runs apart); a tally of the runs by outcome; with
        ``failures``, every job that didn't pass, with its reason, station, attempts and
        diagnoses. Only what the caller sees."""
        window = _window(
            since=since,
            until=until,
            ref=ref,
            event=event,
            project=project,
            lab=lab,
            station=station,
            run_ids=run,
            limit=limit,
        )
        try:
            return history.test_summary(
                daemon.index, daemon.config, window, scope_for(daemon, token), failures
            )
        except HistoryError as e:
            raise HTTPException(400, str(e)) from e

    @r.get(
        "/tests/{test_id}/history",
        response_model=HistoryOut | CaseHistoryOut,
        response_model_exclude_unset=True,
    )
    def test_history(
        test_id: str,
        since: str | None = Query(None, description="ISO time or age (24h, 7d)"),
        until: str | None = None,
        ref: str | None = None,
        event: str | None = None,
        project: str | None = Query(None, description="A policy project"),
        lab: str | None = None,
        station: str | None = None,
        run: Annotated[
            list[str] | None, Query(description="Only these runs (repeat it; at most 1000)")
        ] = None,
        limit: int = Query(history.DEFAULT_LIMIT, ge=1, le=history.MAX_LIMIT),
        variant: str | None = None,
        target: str | None = None,
        measurement: Annotated[
            list[str] | None,
            Query(description="phase.name to include (repeat it); default the 20 most frequent"),
        ] = None,
        case: str | None = Query(
            None, description="One case: its path, or the end of it (test_boot) if unique"
        ),
        token: Principal = read,
    ) -> dict[str, Any]:
        """A test's results across runs, newest first, a series per (project, variant,
        target), each row with its attempts, stations, diagnoses and final attempt's numeric
        measurements. ``test_id``: the plan's test id, or ``<plan>/<test>`` (``~`` for ``/``).
        With ``case``: that case's results instead, a row per job that recorded it, with its
        status, duration and message, and the same figures. 404 if the caller sees no run of
        the test at all."""
        window = _window(
            since=since,
            until=until,
            ref=ref,
            event=event,
            project=project,
            lab=lab,
            station=station,
            run_ids=run,
            limit=limit,
        )
        try:
            if case is not None:
                got = history.case_history(
                    daemon.index,
                    daemon.config,
                    ResultsTree(daemon.home.results),
                    test_id.replace("~", "/"),
                    case,
                    window,
                    scope_for(daemon, token),
                    variant=variant,
                    target=target,
                )
            else:
                got = history.test_history(
                    daemon.index,
                    daemon.config,
                    test_id.replace("~", "/"),
                    window,
                    scope_for(daemon, token),
                    variant=variant,
                    target=target,
                    measurements=measurement or (),
                )
        except HistoryError as e:
            raise HTTPException(400, str(e)) from e
        if not got.pop("found"):
            raise HTTPException(404, f"no test {test_id}")
        return got

    @r.get("/timeline", response_model=TimelineOut, response_model_exclude_unset=True)
    def timeline(
        since: str | None = Query(None, description="ISO time or age; default 24h before until"),
        until: str | None = Query(None, description="ISO time or age; default now"),
        lab: str | None = None,
        station: str | None = None,
        project: str | None = Query(None, description="Only this policy project's attempts"),
        token: Principal = read,
    ) -> dict[str, Any]:
        """The stations' use over a window (at most 7 days and 5000 attempts): per lane, its
        attempts and state bands (leased, resetting, held for a run's next job, restoring the
        known-good image, suspect, quarantined, drained), and its busy and held seconds.
        Another project's attempt on a station the caller sees is a ``busy`` bar."""
        window = Window(since=since, until=until, lab=lab, station=station, project=project)
        try:
            return history.timeline_data(
                daemon.index, window, scope_for(daemon, token), config=daemon.config
            )
        except HistoryError as e:
            raise HTTPException(400, str(e)) from e

    return r
