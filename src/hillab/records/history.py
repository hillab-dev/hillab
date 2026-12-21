"""The history and timeline queries (decision 0017, section 4): one layer that the API, the
CLI, the MCP server and the static report all use.

* ``test_history``: one test's results across runs, a series per (project, variant, target).
* ``test_summary``: every test's figures over a window, a run tally, and (``failures``) every
  job that didn't pass: what a soak's script tally collected.
* ``timeline_data``: the stations' use over a window, attempt bars and state bands per lane.

Everything returned is plain data: ISO times, milliseconds and seconds, numbers. History is
keyed by the policy project (``config.project_of(run.repo)``), never the plan's name, which a
pull request can change. What a caller sees is a :class:`HistoryView`, applied in SQL.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, ClassVar

from hillab.util.timefmt import iso, parse_duration, utcnow

if TYPE_CHECKING:
    from pathlib import Path

    from hillab.home import Config
    from hillab.records.index import Index
    from hillab.records.writer import ResultsTree

DEFAULT_LIMIT = 50  # rows per series
MAX_LIMIT = 500
MAX_MEASUREMENTS = 20  # measurement names per series, the most frequent
MAX_SERIES = 500  # series per answer (``truncated`` past that)
MAX_RUN_IDS = 1000  # run ids in one API request (a longer soak list: on the coordinator)
MAX_FAILURES = 1000  # a summary's failures, newest first (``failures_truncated`` past that)
SUMMARY_SINCE = "7d"  # the summary's window when none is given (and no run ids)
TIMELINE_SPAN = timedelta(hours=24)
TIMELINE_MAX_SPAN = timedelta(days=7)
TIMELINE_MAX_ATTEMPTS = 5000
TIMELINE_LOOKBACK = timedelta(hours=24)  # an attempt this long before the window may reach it
OFF_STATION = ("builds", "host", "emulated")  # the lanes of jobs that ran on no station
STATE_BANDS = ("leased", "resetting", "suspect", "quarantined", "drained")
DETAILED = ("suspect", "quarantined", "drained")  # bands whose reason is shown
_CHUNK = 500  # ids per IN (...) list


@dataclass(frozen=True)
class HistoryView:
    """What a caller sees (decisions 0014, 0016): None in a field is everything.

    ``repos``: the repos whose runs it sees whole (None in it: runs with no repo);
    ``job_stations``: the stations on which it sees other projects' jobs (a lab's);
    ``lanes``: the stations whose use it sees (another project's job there: a redacted
    ``busy`` bar). Admins and the Unix socket: ``HistoryView.ALL``.

    A scope with ``repos`` or ``job_stations`` set is restricted; then the other one, if
    None, is empty (it fails closed)."""

    repos: frozenset[str | None] | None = None
    job_stations: frozenset[str] | None = None
    lanes: frozenset[str] | None = None

    ALL: ClassVar[HistoryView]

    @property
    def restricted(self) -> bool:
        return self.repos is not None or self.job_stations is not None

    @property
    def visible_repos(self) -> frozenset[str | None] | None:
        """The repos seen whole, for the queries: None (everything) unless restricted."""
        if not self.restricted:
            return None
        return self.repos if self.repos is not None else frozenset()

    @property
    def visible_stations(self) -> frozenset[str] | None:
        """The stations on which other projects' jobs are seen: None unless restricted."""
        if not self.restricted:
            return None
        return self.job_stations if self.job_stations is not None else frozenset()


HistoryView.ALL = HistoryView()


@dataclass(frozen=True)
class Window:
    """Which runs: ``since`` and ``until`` are ISO times or ages (``24h``, ``7d``); ``project``
    a policy project; ``lab`` and ``station`` where the job (its final attempt) ran; ``run_ids``
    exactly these runs; ``limit`` rows per series (newest first, at most 500)."""

    since: str | None = None
    until: str | None = None
    ref: str | None = None
    event: str | None = None
    project: str | None = None
    lab: str | None = None
    station: str | None = None
    run_ids: tuple[str, ...] | None = None
    limit: int = DEFAULT_LIMIT


class HistoryError(ValueError):
    """A window or filter that can't be answered (a bad time, a span too long): a 400."""


# ------------------------------------------------------------------ times
def parse_time(text: str, now: datetime | None = None) -> datetime:
    """An ISO time (``2026-12-01``, ``2026-12-01T10:00:00Z``, ``...+02:00``; no zone is UTC)
    or an age before ``now`` (``30m``, ``24h``, ``7d``); always in UTC."""
    value = text.strip()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        pass
    else:
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    if value and not value.replace(".", "", 1).isdigit():
        try:
            return ((now or utcnow()) - timedelta(seconds=parse_duration(value))).astimezone(UTC)
        except ValueError:
            pass
    raise HistoryError(f"not a time: {text!r}; use an ISO time or an age such as 24h or 7d")


def _when(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _bounds(
    window: Window, now: datetime, default_since: str | None = None
) -> tuple[str | None, str | None]:
    since = window.since if window.since is not None else default_since
    a = parse_time(since, now) if since else None
    b = parse_time(window.until, now) if window.until else None
    if a is not None and b is not None and a >= b:
        raise HistoryError("since must be before until")
    return (iso(a) if a else None, iso(b) if b else None)


def _limit(n: int) -> int:
    if n < 1:
        raise HistoryError("limit must be at least 1")
    return min(n, MAX_LIMIT)


# ------------------------------------------------------------------ projects and scope
def project_of(config: Config | None, repo: str | None) -> str | None:
    return config.project_of(repo) if config is not None else None


def repos_of(index: Index, config: Config | None, project: str) -> list[str | None]:
    """The repos whose runs are ``project``'s (resolved over the index's repos)."""
    return [r for r in index.distinct_repos() if project_of(config, r) == project]


def split_test(test_id: str) -> tuple[str, str | None]:
    """A test id as given: ``smoke`` (any plan), or ``<plan>/smoke`` (that plan's)."""
    plan, sep, test = test_id.rpartition("/")
    return (test, plan) if sep and plan and test else (test_id, None)


def _filters(
    index: Index,
    config: Config | None,
    window: Window,
    scope: HistoryView,
    since: str | None,
    until: str | None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "since": since,
        "until": until,
        "ref": window.ref,
        "event": window.event,
        "lab": window.lab,
        "station": window.station,
        "run_ids": window.run_ids,
    }
    if window.project is not None:
        out["repos"] = repos_of(index, config, window.project)
    if scope.restricted:
        out["visible_repos"] = scope.visible_repos
        out["visible_stations"] = scope.visible_stations
    return out


def _chunks(ids: Sequence[str]) -> Iterator[list[str]]:
    for i in range(0, len(ids), _CHUNK):
        yield list(ids[i : i + _CHUNK])


# ------------------------------------------------------------------ rows and figures
def _rows(
    index: Index,
    jobs: list[dict[str, Any]],
    *,
    measurements: Sequence[str] = (),
    cap: int | None = MAX_MEASUREMENTS,
    with_values: bool = True,
    scope: HistoryView = HistoryView.ALL,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """History rows for these jobs (newest first, as given), and the measurement names their
    ``values`` carry (``phase.name``, with unit; the most frequent first).

    A job the caller sees only through a lab (its final station): a try on a station whose
    use the caller doesn't see (not in ``scope.lanes`` nor ``scope.job_stations``) keeps its
    place, status and times, with ``station`` None, and is left out of ``stations``."""
    ids = [j["id"] for j in jobs]
    tries: dict[str, list[dict[str, Any]]] = {}
    for chunk in _chunks(ids):
        for a in index.attempts_of(chunk):
            tries.setdefault(a["job_id"], []).append(a)
    repos = scope.visible_repos
    if repos is not None and scope.lanes is not None:
        shown = scope.lanes | (scope.visible_stations or frozenset())
        for j in jobs:
            if j.get("repo") not in repos:  # seen through a lab
                tries[j["id"]] = [
                    a
                    if a["station_id"] is None or a["station_id"] in shown
                    else {**a, "station_id": None}
                    for a in tries.get(j["id"], [])
                ]
    finals = {j: a[-1]["n"] for j, a in tries.items() if a}
    values: dict[str, dict[str, float]] = {}
    names: Counter[str] = Counter()
    units: dict[str, tuple[str | None, str | None]] = {}
    if with_values:
        for chunk in _chunks(ids):
            for m in index.measurements_of(chunk):
                if m["value"] is None or finals.get(m["job_id"]) != m["attempt"]:
                    continue  # text, monitors (no single value), earlier attempts
                name = f"{m['phase']}.{m['name']}"
                names[name] += 1
                units.setdefault(name, (m["unit"], m["display_unit"]))
                values.setdefault(m["job_id"], {})[name] = m["value"]
    if measurements:
        chosen = [n for n in measurements if n in names]
    else:
        chosen = [n for n, _ in names.most_common(cap)]
    keep = set(chosen)
    rows = []
    for j in jobs:
        ts = tries.get(j["id"], [])
        last = ts[-1] if ts else None
        stations: list[str] = []
        for a in ts:
            if a["station_id"] and a["station_id"] not in stations:
                stations.append(a["station_id"])
        rows.append(
            {
                "run_id": j["run_id"],
                "job_id": j["id"],
                "key": j["key"],
                "started_at": j.get("started_at"),
                "commit": j.get("commit"),
                "ref": j.get("ref"),
                "event": j.get("event"),
                "plan": j.get("plan"),
                "status": j["status"],
                "reason": j.get("reason"),
                "attempts": j["attempts"] or len(ts),
                "flaky": bool(j.get("flaky")),
                "retried_pass": bool(j.get("retried_pass")),
                "flaky_cases": json.loads(j["flaky_cases"]) if j.get("flaky_cases") else [],
                "muted": j.get("muted"),
                "artifact": j.get("artifact"),
                "station": j.get("station_id"),
                "stations": stations,
                "duration_ms": last["duration_ms"] if last else None,
                "codes": sorted({c for a in ts for c in a["codes"]}),
                # ran under emulation (decision 0009): kept out of the native figures
                "emulated": any(a.get("emulated") for a in ts),
                "tries": [
                    {
                        "n": a["n"],
                        "status": a["status"],
                        "station": a["station_id"],
                        "started_at": a["started_at"],
                        "duration_ms": a["duration_ms"],
                        "emulated": bool(a.get("emulated")),
                        "codes": a["codes"],
                    }
                    for a in ts
                ],
                "values": {k: v for k, v in values.get(j["id"], {}).items() if k in keep},
            }
        )
    meta = [{"name": n, "unit": units[n][0], "display_unit": units[n][1]} for n in chosen]
    return rows, meta


def _flaky_cases(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The cases stored flaky in these rows, the most often first: each with how many of the
    rows found it flaky (decision 0024: a case's own history key, ``<test>::<path>``)."""
    n: Counter[str] = Counter(c for r in rows for c in r["flaky_cases"])
    return [{"case": c, "flaky": k} for c, k in sorted(n.items(), key=lambda x: (-x[1], x[0]))]


def figures(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Pass rate, retries, flakiness, durations and per-station counts over these rows (one
    kind: native, or emulated)."""
    status = Counter(r["status"] for r in rows)
    decided = status["passed"] + status["failed"]
    durations = [r["duration_ms"] for r in rows if r["status"] == "passed" and r["duration_ms"]]
    by_station: dict[str, Counter[str]] = {}
    passes_on: dict[str, list[int]] = {}
    for r in rows:
        for t in r["tries"]:
            if t["station"]:
                by_station.setdefault(t["station"], Counter())[t["status"]] += 1
                if t["status"] == "passed" and t["duration_ms"]:
                    passes_on.setdefault(t["station"], []).append(t["duration_ms"])
    return {
        "runs": len(rows),
        "passed": status["passed"],
        "failed": status["failed"],
        "broken": status["broken"],
        "other": len(rows) - decided - status["broken"],
        "pass_rate": round(status["passed"] / decided, 4) if decided else None,
        "first_try": sum(1 for r in rows if r["status"] == "passed" and r["attempts"] <= 1),
        "retried": sum(1 for r in rows if r["attempts"] > 1),
        # decision 0024: stored at record time; the rate over the runs that passed or failed
        "flaky": sum(1 for r in rows if r["flaky"]),
        "flaky_rate": round(sum(1 for r in rows if r["flaky"]) / decided, 4) if decided else None,
        "retried_pass": sum(1 for r in rows if r["retried_pass"]),
        "muted": sum(1 for r in rows if r["muted"]),
        "flaky_cases": _flaky_cases(rows),
        "duration_ms": {
            "median": statistics.median(durations),
            "min": min(durations),
            "max": max(durations),
        }
        if durations
        else None,
        "stations": [
            {
                "id": sid,
                "attempts": sum(c.values()),
                "passed": c["passed"],
                "failed": c["failed"],
                "broken": c["broken"],
                "median_ms": statistics.median(passes_on[sid]) if passes_on.get(sid) else None,
            }
            for sid, c in sorted(by_station.items())
        ],
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Native rows' figures, with the emulated rows' apart (``emulated``; None if none)."""
    native = [r for r in rows if not r["emulated"]]
    emulated = [r for r in rows if r["emulated"]]
    return {**figures(native), "emulated": figures(emulated) if emulated else None}


def _group(
    config: Config | None, jobs: list[dict[str, Any]], limit: int
) -> list[tuple[tuple[Any, ...], list[dict[str, Any]], bool]]:
    """Jobs (newest first) into series by (project, test, variant, target): each cut to
    ``limit``, with whether more were there."""
    series: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for j in jobs:
        key = (project_of(config, j["repo"]), j["test_id"], j["variant"], j["target"])
        series.setdefault(key, []).append(j)
    out = []
    for key in sorted(series, key=lambda k: tuple("" if v is None else str(v) for v in k)):
        rows = series[key]
        out.append((key, rows[:limit], len(rows) > limit))
    return out


def _series_head(key: tuple[Any, ...], jobs: list[dict[str, Any]]) -> dict[str, Any]:
    project, test, variant, target = key
    return {
        "project": project,
        "test": test,
        "plan": jobs[0].get("plan") if jobs else None,
        "variant": variant,
        "target": target,
    }


# ------------------------------------------------------------------ the queries
def _test_series(
    index: Index,
    config: Config | None,
    test_id: str,
    window: Window,
    scope: HistoryView,
    variant: str | None,
    target: str | None,
    now: datetime | None,
) -> tuple[
    str,
    str | None,
    str | None,
    str | None,
    bool,
    list[tuple[tuple[Any, ...], list[dict[str, Any]], bool]],
]:
    """A test's jobs in the window, grouped into series: (test, plan, since, until, found,
    groups). ``found``: the caller sees a run of the test at some time."""
    test, plan = split_test(test_id)
    limit = _limit(window.limit)
    since, until = _bounds(window, now or utcnow())
    filters = _filters(index, config, window, scope, since, until)
    jobs = index.history_jobs(
        kind="test",
        test_id=test,
        plan=plan,
        variant=variant,
        target=target,
        per_series=limit + 1,
        **filters,
    )
    found = bool(jobs) or bool(
        index.history_jobs(
            kind="test",
            test_id=test,
            plan=plan,
            visible_repos=filters.get("visible_repos"),
            visible_stations=filters.get("visible_stations"),
            limit=1,
        )
    )
    return test, plan, since, until, found, _group(config, jobs, limit)


def test_history(
    index: Index,
    config: Config | None,
    test_id: str,
    window: Window = Window(),
    scope: HistoryView = HistoryView.ALL,
    variant: str | None = None,
    target: str | None = None,
    measurements: Sequence[str] = (),
    *,
    measurement_cap: int | None = MAX_MEASUREMENTS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One test's results across runs: a series per (project, variant, target), rows newest
    first, each with its final attempt's numeric measurements (``values``; up to 20 names per
    series, the most frequent, unless ``measurements`` names them) and the series' figures.

    ``test_id``: the plan's test id (``smoke``), or ``<plan>/smoke`` for one plan's runs only.
    ``found`` is False when the caller sees no run of the test at any time (a 404)."""
    test, plan, since, until, found, groups = _test_series(
        index, config, test_id, window, scope, variant, target, now
    )
    series = []
    for key, rows, truncated in groups[:MAX_SERIES]:
        out_rows, names = _rows(
            index, rows, measurements=measurements, cap=measurement_cap, scope=scope
        )
        series.append(
            {
                **_series_head(key, rows),
                "truncated": truncated,
                "measurements": names,
                "summary": summarize(out_rows),
                "rows": out_rows,
            }
        )
    return {
        "test": test,
        "plan": plan,
        "since": since,
        "until": until,
        "found": found,
        "truncated": len(groups) > MAX_SERIES,
        "series": series,
    }


test_history.__test__ = False  # type: ignore[attr-defined]  # pytest: not a test


def test_summary(
    index: Index,
    config: Config | None,
    window: Window = Window(),
    scope: HistoryView = HistoryView.ALL,
    failures: bool = False,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Every test's figures over the window (default: the last 7 days, unless run ids are
    given), a series per (project, test, variant, target), each over its newest ``limit``
    jobs (at most 500 series, ``truncated`` past that); a tally of the window's runs by
    outcome (every run in it: the window bounds it); with ``failures``, the newest 1000 jobs
    that didn't pass (``failures_truncated`` past that), each with its run, key, status,
    reason, station, attempts and diagnosis codes."""
    limit = _limit(window.limit)
    default = None if window.run_ids is not None else SUMMARY_SINCE
    since, until = _bounds(window, now or utcnow(), default)
    filters = _filters(index, config, window, scope, since, until)
    jobs = index.history_jobs(kind="test", per_series=limit + 1, **filters)
    groups = _group(config, jobs, limit)
    series = []
    for key, rows, truncated in groups[:MAX_SERIES]:
        out_rows, _ = _rows(index, rows, with_values=False, scope=scope)
        series.append(
            {
                **_series_head(key, rows),
                "truncated": truncated,
                "latest": out_rows[0]["status"] if out_rows else None,
                "latest_run": out_rows[0]["run_id"] if out_rows else None,
                "summary": summarize(out_rows),
            }
        )
    runs = index.history_runs(kind="test", **filters)
    tally = Counter(r["outcome"] or "unknown" for r in runs)
    out: dict[str, Any] = {
        "since": since,
        "until": until,
        "runs": {"total": len(runs), "outcomes": dict(sorted(tally.items()))},
        "truncated": len(groups) > MAX_SERIES,
        "series": series,
    }
    if failures:
        bad = index.history_jobs(kind="test", failing=True, limit=MAX_FAILURES + 1, **filters)
        out["failures_truncated"] = len(bad) > MAX_FAILURES
        bad = bad[:MAX_FAILURES]
        rows, _ = _rows(index, bad, with_values=False, scope=scope)
        out["failures"] = [
            {
                "run_id": r["run_id"],
                "job_id": r["job_id"],
                "key": r["key"],
                "project": project_of(config, j["repo"]),
                "test": j["test_id"],
                "variant": j["variant"],
                "target": j["target"],
                "started_at": r["started_at"],
                "status": r["status"],
                "reason": r["reason"],
                "station": r["station"],
                "stations": r["stations"],
                "attempts": r["attempts"],
                "codes": r["codes"],
                "emulated": r["emulated"],
            }
            for j, r in zip(bad, rows, strict=True)
        ]
    return out


test_summary.__test__ = False  # type: ignore[attr-defined]  # pytest: not a test


# ------------------------------------------------------------------ cases
# A case is a leaf of a test's results tree (a pytest test, a Twister case, a ptest), named by
# its path. The index keeps only the leaves that didn't pass (decision 0024: a ptest suite has
# thousands), so a case's history reads its jobs' records, as the flaky look-back does. The
# index still picks the jobs (window, scope, series), so the case and the job agree on which
# runs there are.
#
# A case in an attempt that wasn't decided (``broken``: the lab's fault) is ``broken``, whatever
# its runner said: as for flaky (decision 0024), such an attempt is no evidence on the code.
# ``recorded`` keeps what the runner said. A skipped case stays ``skipped``.
DECIDED = ("passed", "failed")
MAX_CANDIDATES = 20  # paths offered when a case name matches none, or several


def _record_leaves(path: Path) -> dict[str, dict[str, Any]] | None:
    """A record's leaves by path (status, duration, message); None if it can't be read.
    Plain JSON, not the model: a suite's record holds hundreds of cases."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    out: dict[str, dict[str, Any]] = {}

    def walk(node: Any, prefix: str) -> None:
        if not isinstance(node, dict) or not isinstance(node.get("name"), str):
            return
        here = f"{prefix}/{node['name']}" if prefix else node["name"]
        children = node.get("children") or []
        if not children:
            out[here] = {
                "status": node.get("status") or "skipped",
                "duration_ms": node.get("duration_ms"),
                "message": node.get("message"),
            }
        for c in children:
            walk(c, here)

    for c in data.get("cases") or [] if isinstance(data, dict) else []:
        walk(c, "")
    return out


def _counted(leaf_status: str, attempt_status: str | None) -> str:
    """A case's status as history counts it: the lab's attempts are no evidence."""
    if attempt_status in DECIDED or leaf_status == "skipped":
        return leaf_status
    return "broken"


def _job_leaves(
    results: ResultsTree, rows: list[dict[str, Any]]
) -> list[dict[int, dict[str, dict[str, Any]]]]:
    """For each history row, its attempts' leaves by attempt number (an unreadable record:
    no leaves)."""
    out = []
    for r in rows:
        by_n: dict[int, dict[str, dict[str, Any]]] = {}
        for t in r["tries"]:
            got = _record_leaves(
                results.attempt_dir(r["run_id"], r["job_id"], t["n"]) / "record.json"
            )
            by_n[t["n"]] = got or {}
        out.append(by_n)
    return out


def _case_row(
    r: dict[str, Any], leaves: dict[int, dict[str, dict[str, Any]]], path: str
) -> dict[str, Any] | None:
    """One job's row for one case; None if its final attempt didn't record the case."""
    if not r["tries"]:
        return None
    last = r["tries"][-1]
    leaf = leaves.get(last["n"], {}).get(path)
    if leaf is None:
        return None
    tries = []
    for t in r["tries"]:
        lf = leaves.get(t["n"], {}).get(path)
        tries.append(
            {
                "n": t["n"],
                "status": _counted(lf["status"], t["status"]) if lf else None,
                "attempt_status": t["status"],
                "station": t["station"],
                "started_at": t["started_at"],
                "duration_ms": lf["duration_ms"] if lf else None,
                "emulated": t["emulated"],
            }
        )
    status = _counted(leaf["status"], last["status"])
    return {
        "run_id": r["run_id"],
        "job_id": r["job_id"],
        "key": r["key"],
        "started_at": r["started_at"],
        "commit": r["commit"],
        "ref": r["ref"],
        "event": r["event"],
        "plan": r["plan"],
        "status": status,
        "recorded": leaf["status"],
        "job_status": r["status"],
        "attempts": r["attempts"],
        "flaky": path in r["flaky_cases"],
        "retried_pass": status == "passed" and any(t["status"] == "failed" for t in tries[:-1]),
        "station": r["station"],
        "stations": r["stations"],
        "duration_ms": leaf["duration_ms"],
        "message": leaf["message"],
        "codes": r["codes"],
        "emulated": r["emulated"],
        "tries": tries,
    }


def _case_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The job summary's figures over one case's rows (no muted or flaky cases: a job's)."""

    def one(rs: list[dict[str, Any]]) -> dict[str, Any]:
        f = figures([{**r, "muted": None, "flaky_cases": []} for r in rs])
        f.pop("muted")
        f.pop("flaky_cases")
        return f

    native = [r for r in rows if not r["emulated"]]
    emulated = [r for r in rows if r["emulated"]]
    return {**one(native), "emulated": one(emulated) if emulated else None}


def match_case(paths: Iterable[str], name: str) -> list[str]:
    """The paths ``name`` names: itself if it is one; else those ending in it at a ``/`` or
    ``::`` (``test_boot`` for ``tests/test_boot.py/test_boot``); else those containing it."""
    every = sorted(set(paths))
    if name in every:
        return [name]
    tail = [p for p in every if p.endswith(("/" + name, "::" + name))]
    return tail or [p for p in every if name in p]


def case_history(
    index: Index,
    config: Config | None,
    results: ResultsTree,
    test_id: str,
    case: str,
    window: Window = Window(),
    scope: HistoryView = HistoryView.ALL,
    variant: str | None = None,
    target: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One case's results across runs: per series of the test (project, variant, target), a
    row per job whose final attempt recorded the case, newest first, and its figures.

    The window and the scope pick the jobs as for :func:`test_history` (``limit``: jobs of the
    test per series, so a case missing from some of them has fewer rows; ``absent`` counts
    those). ``case``: a case path, or the end of one (``test_boot``) if only one path ends so;
    otherwise ``case`` is unresolved and ``candidates`` lists up to 20 paths that match. A
    row's ``status`` is the case's in the final attempt (``broken`` in an attempt the lab
    broke; ``recorded``: the runner's own), ``flaky`` from the job's stored flaky cases,
    ``retried_pass`` when an earlier attempt failed it."""
    test, plan, since, until, found, groups = _test_series(
        index, config, test_id, window, scope, variant, target, now
    )
    scanned = []
    seen: set[str] = set()
    for key, jobs, truncated in groups[:MAX_SERIES]:
        rows, _ = _rows(index, jobs, with_values=False, scope=scope)
        leaves = _job_leaves(results, rows)
        for by_n in leaves:
            for got in by_n.values():
                seen.update(got)
        scanned.append((key, jobs, truncated, rows, leaves))
    matches = match_case(seen, case)
    out: dict[str, Any] = {
        "test": test,
        "plan": plan,
        "case": matches[0] if len(matches) == 1 else case,
        "since": since,
        "until": until,
        "found": found,
        "truncated": len(groups) > MAX_SERIES,
        "series": [],
    }
    if len(matches) != 1:
        out["candidates"] = matches[:MAX_CANDIDATES]
        return out
    path = matches[0]
    for key, jobs, truncated, rows, leaves in scanned:
        case_rows = [
            cr for r, lv in zip(rows, leaves, strict=True) if (cr := _case_row(r, lv, path))
        ]
        if not case_rows:
            continue
        out["series"].append(
            {
                **_series_head(key, jobs),
                "case": path,
                "truncated": truncated,
                "absent": len(rows) - len(case_rows),
                "summary": _case_summary(case_rows),
                "rows": case_rows,
            }
        )
    return out


def series_cases(
    index: Index,
    config: Config | None,
    results: ResultsTree,
    test_id: str,
    window: Window = Window(),
    scope: HistoryView = HistoryView.ALL,
    variant: str | None = None,
    target: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Every case path of each series of the test, over the same jobs as
    :func:`case_history`: per path, its latest status and run, the status before that
    (``previous``, the run before that recorded it), and counts over the rows that recorded it
    (``runs``, ``passed``, ``failed``, ``broken``, ``other``, ``pass_rate``, ``flaky``,
    ``retried_pass``, ``median_ms`` of its passes). Emulated rows count with the rest: a
    series is one variant. Paths sorted; ``runs`` per series is the jobs read."""
    test, plan, since, until, found, groups = _test_series(
        index, config, test_id, window, scope, variant, target, now
    )
    series = []
    for key, jobs, truncated in groups[:MAX_SERIES]:
        rows, _ = _rows(index, jobs, with_values=False, scope=scope)
        leaves = _job_leaves(results, rows)
        paths: set[str] = set()
        for r, by_n in zip(rows, leaves, strict=True):
            if r["tries"]:
                paths.update(by_n.get(r["tries"][-1]["n"], {}))
        cases = []
        for path in sorted(paths):
            crs = [cr for r, lv in zip(rows, leaves, strict=True) if (cr := _case_row(r, lv, path))]
            st = Counter(cr["status"] for cr in crs)
            decided = st["passed"] + st["failed"]
            passes = [
                cr["duration_ms"] for cr in crs if cr["status"] == "passed" and cr["duration_ms"]
            ]
            cases.append(
                {
                    "path": path,
                    "latest": crs[0]["status"],
                    "latest_run": crs[0]["run_id"],
                    "previous": crs[1]["status"] if len(crs) > 1 else None,
                    "runs": len(crs),
                    "passed": st["passed"],
                    "failed": st["failed"],
                    "broken": st["broken"],
                    "other": len(crs) - decided - st["broken"],
                    "pass_rate": round(st["passed"] / decided, 4) if decided else None,
                    "flaky": sum(1 for cr in crs if cr["flaky"]),
                    "retried_pass": sum(1 for cr in crs if cr["retried_pass"]),
                    "median_ms": statistics.median(passes) if passes else None,
                }
            )
        series.append(
            {
                **_series_head(key, jobs),
                "truncated": truncated,
                "runs": len(rows),
                "cases": cases,
            }
        )
    return {
        "test": test,
        "plan": plan,
        "since": since,
        "until": until,
        "found": found,
        "truncated": len(groups) > MAX_SERIES,
        "series": series,
    }


def series_case_rows(
    index: Index,
    config: Config | None,
    results: ResultsTree,
    test_id: str,
    window: Window = Window(),
    scope: HistoryView = HistoryView.ALL,
    variant: str | None = None,
    target: str | None = None,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Every case's rows, per series of the test, in one pass over the jobs' records: what
    :func:`case_history` gives one case, for all of them (the report's case pages). Per
    series: its head, ``runs`` (the jobs read) and ``cases``, a list of ``{path, rows,
    summary}`` sorted by path, the rows newest first."""
    _, _, _, _, _, groups = _test_series(
        index, config, test_id, window, scope, variant, target, now
    )
    out = []
    for key, jobs, truncated in groups[:MAX_SERIES]:
        rows, _ = _rows(index, jobs, with_values=False, scope=scope)
        leaves = _job_leaves(results, rows)
        by_path: dict[str, list[dict[str, Any]]] = {}
        for r, lv in zip(rows, leaves, strict=True):
            if not r["tries"]:
                continue
            for path in lv.get(r["tries"][-1]["n"], {}):
                if cr := _case_row(r, lv, path):
                    by_path.setdefault(path, []).append(cr)
        out.append(
            {
                **_series_head(key, jobs),
                "truncated": truncated,
                "runs": len(rows),
                "cases": [
                    {"path": p, "rows": crs, "summary": _case_summary(crs)}
                    for p, crs in sorted(by_path.items())
                ],
            }
        )
    return out


# ------------------------------------------------------------------ the timeline
def lane_of(a: dict[str, Any]) -> str:
    """An attempt's lane: its station, else ``builds``, ``host`` or ``emulated``."""
    if a.get("station_id"):
        return a["station_id"]
    if a.get("kind") == "build" or "/build:" in (a.get("test_id") or ""):
        return "builds"
    return "emulated" if a.get("variant_kind") == "emulated" else "host"


def bands_of(
    events: Iterable[dict[str, Any]], since: datetime, until: datetime
) -> list[dict[str, Any]]:
    """One station's state bands over ``[since, until]`` from its events (oldest first, with
    those in force at ``since``): a band per state other than ``ready`` (``leased``,
    ``resetting``, ``suspect``, ``quarantined``, ``drained``), ``held`` from a ``hold`` to
    the next lease (reused) or ``hold_end``, and ``restoring`` from ``hold_end`` (or
    ``restore``, after an ordinary job) to ``known_good`` (the known-good image written back)."""
    out: list[dict[str, Any]] = []

    def close(state: str | None, start: datetime | None, end: datetime, extra: dict[str, Any]):
        if state is None or start is None:
            return
        a, b = max(start, since), min(end, until)
        if b > a:
            out.append({"state": state, "start": iso(a), "end": iso(b), **extra})

    state: str | None = None
    state_at: datetime | None = None
    state_extra: dict[str, Any] = {}
    overlay: str | None = None
    overlay_at: datetime | None = None
    for e in events:
        at = _when(e["at"])
        if at is None:
            continue
        kind = e["kind"] or ""
        if "->" in kind:
            new = kind.split("->", 1)[1]
            close(overlay, overlay_at, at, {})
            overlay = None
            if new != state:
                if state in STATE_BANDS:
                    close(state, state_at, at, state_extra)
                state, state_at, state_extra = new, at, {}
                owner = e.get("job_id") or ""
                if new == "leased" and owner.startswith("lease:"):
                    state_extra = {"by": owner.removeprefix("lease:")}  # a person's lease
                elif new in DETAILED and e.get("detail"):
                    state_extra = {"detail": e["detail"]}
        elif kind == "hold":
            close(overlay, overlay_at, at, {})
            overlay, overlay_at = "held", at
        elif kind in ("hold_end", "restore"):
            close(overlay, overlay_at, at, {})
            overlay, overlay_at = "restoring", at
        elif kind == "known_good":
            close(overlay, overlay_at, at, {})
            overlay = None
    if state in STATE_BANDS:
        close(state, state_at, until, state_extra)
    close(overlay, overlay_at, until, {})
    return sorted(out, key=lambda b: (b["start"], b["end"]))


def covered_s(spans: Iterable[tuple[datetime, datetime]]) -> float:
    """Seconds covered by at least one span (overlaps counted once)."""
    total, cur_s, cur_e = 0.0, None, None
    for s, e in sorted(spans):
        if cur_e is None or s > cur_e:
            if cur_s is not None and cur_e is not None:
                total += (cur_e - cur_s).total_seconds()
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_s is not None and cur_e is not None:
        total += (cur_e - cur_s).total_seconds()
    return total


def timeline_data(
    index: Index,
    window: Window = Window(),
    scope: HistoryView = HistoryView.ALL,
    *,
    config: Config | None = None,
    now: datetime | None = None,
    max_attempts: int = TIMELINE_MAX_ATTEMPTS,
) -> dict[str, Any]:
    """The stations' use over ``[since, until)`` (default: the last 24 hours; at most 7 days
    and the newest 5000 attempts, ``truncated`` past that): per lane, attempt bars and state
    bands, and the seconds it was busy (an attempt or a lease) and held for a run's next job.
    An attempt that started up to 24 hours before ``since`` and ran into the window is in it;
    bars and busy seconds are clipped to the window (a bar's ``duration_ms`` is the attempt's).

    On a lane the caller sees, another project's attempt is a redacted ``busy`` bar (lane and
    times only). ``window.project`` needs ``config`` (policy projects)."""
    now = now or utcnow()
    until = parse_time(window.until, now) if window.until else now
    since = parse_time(window.since, now) if window.since else until - TIMELINE_SPAN
    if since >= until:
        raise HistoryError("since must be before until")
    if until - since > TIMELINE_MAX_SPAN:
        raise HistoryError("a timeline spans at most 7 days")
    since_iso, until_iso = iso(since), iso(until)
    repos = repos_of(index, config, window.project) if window.project is not None else None

    def between(a: datetime, b: datetime, limit: int | None) -> list[dict[str, Any]]:
        return index.attempts_between(
            iso(a),
            iso(b),
            lanes=scope.lanes,
            visible_repos=scope.visible_repos,
            visible_stations=scope.visible_stations,
            repos=repos,
            lab=window.lab,
            station=window.station,
            run_ids=window.run_ids,
            limit=limit,
        )

    def end_of(a: dict[str, Any]) -> datetime | None:
        start = _when(a["started_at"])
        return start + timedelta(milliseconds=max(a["duration_ms"] or 0, 0)) if start else None

    rows = between(since, until, max_attempts + 1)
    truncated = len(rows) > max_attempts
    if not truncated:  # and those still going at ``since`` (started up to a day before)
        rows += [
            a
            for a in between(since - TIMELINE_LOOKBACK, since, None)
            if (e := end_of(a)) is not None and e > since
        ]
        truncated = len(rows) > max_attempts
    rows = rows[:max_attempts]
    bars: list[dict[str, Any]] = []
    spans: dict[str, list[tuple[datetime, datetime]]] = {}
    whole: set[str] = set()  # lanes with a bar the caller sees whole
    for a in reversed(rows):  # oldest first
        began, ended = _when(a["started_at"]), end_of(a)
        if began is None or ended is None:
            continue
        start, end = max(began, since), max(min(ended, until), max(began, since))
        lane = lane_of(a)
        spans.setdefault(lane, []).append((start, end))
        if not a["visible"]:
            bars.append({"lane": lane, "start": iso(start), "end": iso(end), "status": "busy"})
            continue
        whole.add(lane)
        bars.append(
            {
                "lane": lane,
                "start": iso(start),
                "end": iso(end),
                "status": a["status"] or "unknown",
                "run_id": a["run_id"],
                "job_id": a["job_id"],
                "attempt": a["n"],
                "project": project_of(config, a["repo"]),
                "plan": a["plan"],
                "test": a["job_test_id"] or a["test_id"],
                "build": a["build_id"],
                "kind": a["kind"],
                "variant": a["variant"],
                "target": a["target"],
                "duration_ms": a["duration_ms"],
                "emulated": bool(a["emulated"]),
            }
        )

    # state bands: the stations the caller sees, narrowed as the attempts are
    stations: set[str] | None = None
    if window.station is not None:
        stations = {window.station}
    if scope.lanes is not None:
        stations = set(scope.lanes) if stations is None else stations & scope.lanes
    if repos is not None or window.run_ids is not None:  # a project's or some runs' lanes
        # the lanes of the bars the caller sees whole (never a redacted bar's)
        used = {lane for lane in whole if lane not in OFF_STATION}
        stations = used if stations is None else stations & used
    events = (
        index.station_events_between(since_iso, until_iso, stations=stations, lab=window.lab)
        if stations is None or stations
        else []
    )
    by_station: dict[str, list[dict[str, Any]]] = {}
    for e in events:
        by_station.setdefault(e["station_id"], []).append(e)
    bands: list[dict[str, Any]] = []
    held: dict[str, float] = {}
    for sid, evs in by_station.items():
        for b in bands_of(evs, since, until):
            b = {"lane": sid, **b}
            bands.append(b)
            s, e = _when(b["start"]), _when(b["end"])
            assert s is not None and e is not None
            lane_spans = spans.setdefault(sid, [])
            if b["state"] == "leased":
                lane_spans.append((s, e))
            elif b["state"] == "held":
                held[sid] = held.get(sid, 0.0) + (e - s).total_seconds()

    counts = Counter(b["lane"] for b in bars)
    names = sorted(
        spans, key=lambda n: (n in OFF_STATION, OFF_STATION.index(n) if n in OFF_STATION else 0, n)
    )
    lanes = [
        {
            "name": n,
            "station": n not in OFF_STATION,
            "attempts": counts[n],
            "busy_s": round(covered_s(spans[n]), 3),
            "held_s": round(held.get(n, 0.0), 3),
        }
        for n in names
    ]
    return {
        "since": since_iso,
        "until": until_iso,
        "span_s": (until - since).total_seconds(),
        "truncated": truncated,
        "lanes": lanes,
        "attempts": bars,
        "bands": sorted(bands, key=lambda b: (b["lane"], b["start"])),
    }
