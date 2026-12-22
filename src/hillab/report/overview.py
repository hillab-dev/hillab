"""The report's overview page (``index.html``): how it's going across runs.

Built from the run records the report already read and from the index, through the shared
history layer where it has the answer (``test_summary`` for the most flaky tests, the history
queries for newly failing ones). The window is the newest ``report.history`` runs (one
project's, in a ``--project`` report).

What counts where:

* Status counts take every test job, emulated and imported ones included: a status is a
  status wherever it ran.
* Durations, retries and flakiness take native jobs only, as the test pages do: emulation's
  timing isn't the board's, and a test can fail under emulation where it passes on hardware.
  An imported run's jobs ran in someone's CI, not under emulation, so they count.
* Imported runs have no stations, so they add nothing to the stations list.
* The stations list counts a station's own trouble only. A station that went suspect because
  its agent was unreachable or stopping (the event's ``cause``) counts towards that agent's
  outages instead, once per outage however many stations it took with it.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

from hillab.records.history import Window, test_summary
from hillab.report import charts
from hillab.report.history import fmt_ms
from hillab.report.summary import categories
from hillab.util.timefmt import iso

if TYPE_CHECKING:
    from hillab.home import Config
    from hillab.records.models import JobSummary, RunRecord
    from hillab.report.generate import ReportBuilder

LATEST_ROWS = 12  # newest runs per project and branch on the overview; the rest: runs.html
MAX_CAUSES = 10
MAX_LIST = 10  # newly failing, most flaky, stations
SLOWEST = 5
SEVERAL = 3  # timed jobs a run needs for the overview's duration histogram to say something
LABELS = ("severity", "owner")
NOT_SET = "not set"
_CHUNK = 500
# An agent's link-caused station events this close together, with no ``agent_back`` between,
# are one outage: the coordinator marks its stations one after another.
OUTAGE_GAP_S = 600.0


def watched_branches(config: Config) -> list[str]:
    """The branches the chat rooms watch (``notify[].branches``); main and master without any."""
    found: list[str] = []
    for room in config.notify:
        found += [b for b in room.branches if b not in found]
    return found or ["main", "master"]


def short_ref(ref: str | None) -> str | None:
    return ref.removeprefix("refs/heads/") if ref else ref


def _when(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _day(s: str | None) -> str:
    dt = _when(s)
    return dt.astimezone().strftime("%b %d") if dt else ""


def stamp(s: str | None) -> str:
    dt = _when(s)
    return dt.astimezone().strftime("%b %d %H:%M") if dt else ""


def tests_of(run: RunRecord) -> list[JobSummary]:
    return [j for j in run.jobs if j.kind == "test"]


def status_counts(jobs: Iterable[JobSummary]) -> dict[str, int]:
    c = Counter(j.status for j in jobs)
    return {s: c[s] for s in charts.STATUSES}


def counts_text(counts: dict[str, int]) -> str:
    return ", ".join(f"{counts[s]} {s}" for s in charts.STATUSES if counts.get(s)) or "no jobs"


def job_label(j: JobSummary) -> str:
    return f"{j.test_id}:{j.variant}" + (f" @ {j.target}" if j.target else "")


class Finals:
    """Each job's attempts from the index: its final attempt's duration, and whether any
    attempt ran under emulation."""

    def __init__(self, b: ReportBuilder, jobs: Sequence[str]):
        self.duration: dict[str, int | None] = {}
        self.emulated: set[str] = set()
        ids = list(dict.fromkeys(jobs))
        for i in range(0, len(ids), _CHUNK):
            for a in b.index.attempts_of(ids[i : i + _CHUNK]):  # sorted by job, then n
                self.duration[a["job_id"]] = a["duration_ms"]
                if a.get("emulated"):
                    self.emulated.add(a["job_id"])

    def native(self, jobs: Iterable[JobSummary]) -> list[JobSummary]:
        return [j for j in jobs if j.job_id not in self.emulated]


def _seconds(ms: float) -> str:
    return fmt_ms(ms) if ms else "0 s"


def distribution(
    b: ReportBuilder,
    run: RunRecord,
    jobs: list[JobSummary],
    finals: Finals,
    test_pages: dict[tuple[Any, ...], str],
    root: str,
) -> dict[str, Any] | None:
    """A histogram of these jobs' durations (their final attempts) and the slowest named."""
    timed = [(j, finals.duration.get(j.job_id)) for j in jobs]
    timed = [(j, d) for j, d in timed if d is not None]
    if not timed:
        return None
    project = b.project(run.repo)
    slowest = sorted(timed, key=lambda t: -(t[1] or 0))[:SLOWEST]
    return {
        "chart": charts.histogram([d or 0 for _, d in timed], _seconds),
        "n": len(timed),
        "median": fmt_ms(statistics.median(d or 0 for _, d in timed)),
        "slowest": [
            {
                "label": job_label(j),
                "page": (
                    root + p
                    if (p := test_pages.get((project, "test", j.test_id, j.variant, j.target)))
                    else None
                ),
                "duration": fmt_ms(d),
                "emulated": j.job_id in finals.emulated,
            }
            for j, d in slowest
        ],
    }


def newest_durations(
    b: ReportBuilder,
    window: Sequence[RunRecord],
    finals: Finals,
    test_pages: dict[tuple[Any, ...], str],
) -> dict[str, Any] | None:
    """The job-duration histogram of the newest run with several timed native jobs (a small
    imported run's one job says little), and which run that is; None if no run in the window
    has several."""
    first: int | None = None  # the newest run's timed jobs, when it isn't the one shown
    for r in window:
        jobs = tests_of(r)
        if not jobs:
            continue
        d = distribution(b, r, finals.native(jobs), finals, test_pages, "")
        if d is not None and d["n"] >= SEVERAL:
            return {
                **d,
                "run": r,
                "when": stamp(r.started_at),
                "ref": short_ref(r.ref),
                "newest": first is None,
                "newest_n": first,
            }
        if first is None:
            first = d["n"] if d else 0
    return None


def run_charts(
    b: ReportBuilder, run: RunRecord, test_pages: dict[tuple[Any, ...], str]
) -> dict[str, Any]:
    """The run page's charts: its jobs by status as one bar, and its jobs' durations. A run
    is one run, so every test job's time counts here, emulated or not (each is marked)."""
    jobs = tests_of(run)
    finals = Finals(b, [j.job_id for j in jobs])
    return {
        "bar": charts.segmented(status_counts(jobs)) if jobs else None,
        "durations": distribution(b, run, jobs, finals, test_pages, "../"),
        "emulated": sum(1 for j in jobs if j.job_id in finals.emulated),
    }


def _column(r: RunRecord, counts: dict[str, int]) -> dict[str, Any]:
    ref = short_ref(r.ref) or "no ref"
    return {
        "counts": counts,
        "label": _day(r.started_at),
        "href": f"runs/{r.run_id}.html",
        "tip": f"{stamp(r.started_at)} · {ref} · {(r.commit or '')[:10]}: {counts_text(counts)}",
    }


def status_trend(runs: Sequence[RunRecord], depth: int, watched: list[str]) -> list[dict[str, Any]]:
    """Status counts per run, the watched branches' runs apart from the other refs': each
    group's newest ``depth`` runs that had test jobs, oldest first."""
    groups: list[dict[str, Any]] = []
    for key, title, pick in (
        ("watched", ", ".join(watched), lambda r: short_ref(r.ref) in watched),
        ("other", "Other refs", lambda r: short_ref(r.ref) not in watched),
    ):
        chosen = [r for r in runs if pick(r) and tests_of(r)][:depth]
        if not chosen:
            continue
        cols = [_column(r, status_counts(tests_of(r))) for r in reversed(chosen)]
        if len({_day(r.started_at) for r in chosen}) == 1:  # one day: the axis says the time
            for c, r in zip(cols, reversed(chosen), strict=True):
                c["label"] = stamp(r.started_at).rpartition(" ")[2]
        groups.append(
            {
                "key": key,
                "title": title,
                "chart": charts.stacked_columns(cols),
                "rows": [
                    {"run_id": r.run_id, "when": stamp(r.started_at), "ref": short_ref(r.ref), **c}
                    for r, c in zip(reversed(chosen), cols, strict=True)
                ],
            }
        )
    return groups


def latest_by_branch(
    b: ReportBuilder, runs: Sequence[RunRecord], watched: list[str]
) -> tuple[list[dict[str, Any]], int]:
    """The newest run of each project and branch: the watched branches first, then the most
    recent. Returns (rows, how many more there were)."""
    seen: dict[tuple[str | None, str | None], tuple[int, RunRecord]] = {}
    for i, r in enumerate(runs):  # newest first
        seen.setdefault((b.project(r.repo) or r.project, short_ref(r.ref)), (i, r))
    keys = sorted(seen, key=lambda k: (k[1] not in watched, seen[k][0]))
    rows = []
    for project, ref in keys[:LATEST_ROWS]:
        r = seen[(project, ref)][1]
        counts = status_counts(tests_of(r))
        rows.append(
            {
                "run": r,
                "project": project,
                "ref": ref,
                "counts": counts,
                "bar": charts.segmented(counts, w=120, h=8) if any(counts.values()) else None,
                "when": stamp(r.started_at),
            }
        )
    return rows, max(0, len(keys) - LATEST_ROWS)


def causes(b: ReportBuilder, window: Sequence[RunRecord]) -> dict[str, Any]:
    """Failures by cause across the window: diagnosis codes ranked by the jobs they hit, each
    with its count per run (oldest first) as a small multiple on one shared scale."""
    order = list(reversed(window))
    per: dict[str, list[int]] = {}
    known: dict[str, Any] = {}
    for i, r in enumerate(order):
        for c in categories(r, b.links):
            per.setdefault(c.code, [0] * len(order))[i] += len(c.jobs)
            if c.known:
                known[c.code] = c.known
    ranked = sorted(per.items(), key=lambda kv: (-sum(kv[1]), kv[0]))
    shown = ranked[:MAX_CAUSES]
    hi = max((max(v) for _, v in shown), default=0)
    labels = [f"{stamp(r.started_at)} · {r.run_id[-8:]}" for r in order]
    rows = []
    for code, counts in shown:
        tips = [f"{lab}: {n}" for lab, n in zip(labels, counts, strict=True)]
        rows.append(
            {
                "code": code,
                "total": sum(counts),
                "runs": sum(1 for n in counts if n),
                "known": known.get(code),
                "trend": charts.mini_columns(counts, hi, tips),
                "counts": counts,
            }
        )
    return {
        "rows": rows,
        "more": [{"code": c, "total": sum(v)} for c, v in ranked[MAX_CAUSES:]],
        "runs": [{"run_id": r.run_id, "when": stamp(r.started_at)} for r in order],
        "hi": hi,
    }


def newly_failing(
    b: ReportBuilder, window_ids: set[str], test_pages: dict[tuple[Any, ...], str]
) -> list[dict[str, Any]]:
    """Tests that failed in their newest run, in the window, after passing in the run before."""
    repos = None if b.only is None else b.repos(b.only)
    jobs = b.index.history_jobs(kind="test", per_series=2, repos=repos)
    series: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for j in jobs:  # newest first
        key = (b.project(j["repo"]), j["test_id"], j["variant"], j["target"])
        series.setdefault(key, []).append(j)
    out = []
    for (project, test, variant, target), js in series.items():
        if len(js) < 2 or js[0]["run_id"] not in window_ids:
            continue
        if js[0]["status"] != "failed" or js[1]["status"] != "passed":
            continue
        out.append(
            {
                "label": f"{test}:{variant}" + (f" @ {target}" if target else ""),
                "project": project,
                "page": test_pages.get((project, "test", test, variant, target)),
                "run_id": js[0]["run_id"],
                "passed_run": js[1]["run_id"],
                "when": stamp(js[0]["started_at"]),
            }
        )
    out.sort(key=lambda r: (r["run_id"], r["label"]), reverse=True)
    return out[:MAX_LIST]


def most_flaky(
    b: ReportBuilder, window_ids: list[str], test_pages: dict[tuple[Any, ...], str]
) -> list[dict[str, Any]]:
    """Tests with the most flaky verdicts over the window (native runs; stored when each job
    ended), through the same summary the API's ``/tests/summary`` gives."""
    if not window_ids:
        return []
    got = test_summary(b.index, b.config, Window(run_ids=tuple(window_ids), limit=max(1, b.depth)))
    out = []
    for s in got["series"]:
        f = s["summary"]
        if not f["flaky"]:
            continue
        key = (s["project"], "test", s["test"], s["variant"], s["target"])
        out.append(
            {
                "label": f"{s['test']}:{s['variant']}"
                + (f" @ {s['target']}" if s["target"] else ""),
                "project": s["project"],
                "page": test_pages.get(key),
                "flaky": f["flaky"],
                "decided": f["passed"] + f["failed"],
                "retried_pass": f["retried_pass"],
                "latest": s["latest"],
            }
        )
    out.sort(key=lambda r: (-r["flaky"], -r["flaky"] / max(1, r["decided"]), r["label"]))
    return out[:MAX_LIST]


_OLD_UNREACHABLE = re.compile(r"agent (\S+) unreachable")
_OLD_BACK = re.compile(r"agent (\S+) reachable again")


def _legacy_cause(e: dict[str, Any]) -> tuple[str | None, str | None]:
    """(cause, agent) of an event recorded before station events had a cause (index schema
    6), from the detail the coordinator wrote then. New events carry the cause wherever they
    write these words, so only old ones get this far: it can go once no index has them."""
    detail = e.get("detail") or ""
    if e["kind"].startswith("station_diagnosis") and (m := _OLD_UNREACHABLE.fullmatch(detail)):
        return "agent_unreachable", m[1]
    if detail.endswith("its agent is unreachable"):  # a lease that ended in an outage
        return "agent_unreachable", None
    if e["kind"] == "agent_back" and (m := _OLD_BACK.fullmatch(detail)):
        return None, m[1]
    return None, None


def cause_of(e: dict[str, Any]) -> tuple[str | None, str | None]:
    """A station event's (cause, agent): a link code (``LINK_CODES``) when its agent, not the
    station, was why, and that agent's name; (None, None) for the station's own doing."""
    if e.get("cause") or e.get("agent"):
        return e.get("cause"), e.get("agent")
    return _legacy_cause(e)


def _went(e: dict[str, Any]) -> str | None:
    to = e["kind"].rpartition("->")[2] if "->" in e["kind"] else None
    return to if to in ("suspect", "quarantined") else None


def _events(b: ReportBuilder, since: str) -> list[dict[str, Any]]:
    """The window's station events, oldest first (not the ones in force when it opened)."""
    found = [e for e in b.index.station_events_between(since, iso()) if e["at"] >= since]
    found.sort(key=lambda e: (e["at"], e.get("id") or 0))
    return found


def stations(b: ReportBuilder, since: str | None) -> list[dict[str, Any]]:
    """Stations that went suspect or quarantined on their own since ``since`` (not because
    their agent was away: see ``agents``), the latest first, with what they are now.
    Imported runs ran on no station: they have no part here."""
    if since is None:
        return []
    found: dict[str, dict[str, Any]] = {}
    for e in _events(b, since):
        to = _went(e)
        if to is None or cause_of(e)[0] is not None:
            continue
        s = found.setdefault(e["station_id"], {"suspect": 0, "quarantined": 0, "last": ""})
        s[to] += 1
        s["last"] = max(s["last"], e["at"])
    now = b.state.station_states()
    from hillab.report.generate import slug

    out = [
        {
            "id": sid,
            "page": f"stations/{slug(sid)}.html",
            "suspect": s["suspect"],
            "quarantined": s["quarantined"],
            "when": stamp(s["last"]),
            "at": s["last"],
            "state": (now.get(sid) or {}).get("state") or "ready",
        }
        for sid, s in found.items()
    ]
    out.sort(key=lambda r: r["at"], reverse=True)
    return out[:MAX_LIST]


def agents(b: ReportBuilder, since: str | None) -> list[dict[str, Any]]:
    """Agents whose stations went suspect because the agent was unreachable or stopping,
    since ``since``: how many times (an outage counts once, however many stations it took),
    when last, and how many stations it took. The latest first; none if there were none."""
    if since is None:
        return []
    seen: dict[str, dict[str, Any]] = {}
    for e in _events(b, since):
        cause, agent = cause_of(e)
        if agent is None:
            continue
        a = seen.setdefault(
            agent, {"times": 0, "last": "", "stations": set(), "open": False, "prev": None}
        )
        if e["kind"] == "agent_back":
            a["open"] = False  # the next one is a new outage
            continue
        if cause is None or _went(e) != "suspect":
            continue
        at = _when(e["at"])
        gap = (at - a["prev"]).total_seconds() if at and a["prev"] else None
        if not a["open"] or gap is None or gap > OUTAGE_GAP_S:
            a["times"] += 1
        a["open"], a["prev"] = True, at
        a["last"] = e["at"]
        a["stations"].add(e["station_id"])
    out = [
        {
            "name": name,
            "times": a["times"],
            "stations": len(a["stations"]),
            "when": stamp(a["last"]),
            "at": a["last"],
        }
        for name, a in seen.items()
        if a["times"]
    ]
    out.sort(key=lambda r: r["at"], reverse=True)
    return out[:MAX_LIST]


def labelled(b: ReportBuilder, window: Sequence[RunRecord]) -> list[dict[str, Any]]:
    """Failing and broken jobs over the window by their ``severity`` and ``owner`` labels, as
    the latest attempt's record has them. A label nobody set is left out."""
    tally: dict[str, Counter[tuple[str, str]]] = {k: Counter() for k in LABELS}
    for r in window:
        for j in tests_of(r):
            if j.status not in ("failed", "broken"):
                continue
            try:
                rec = b.latest_record(r.run_id, j.job_id)
            except (OSError, ValueError):
                rec = None
            labels = rec.labels if rec else {}
            for k in LABELS:
                tally[k][(labels.get(k) or NOT_SET, j.status)] += 1
    out = []
    for k in LABELS:
        values = sorted({v for v, _ in tally[k]})
        if values in ([], [NOT_SET]):
            continue
        rows = [
            {"value": v, "failed": tally[k][(v, "failed")], "broken": tally[k][(v, "broken")]}
            for v in values
        ]
        rows.sort(key=lambda x: (x["value"] == NOT_SET, -(x["failed"] + x["broken"]), x["value"]))
        hi = max(x["failed"] + x["broken"] for x in rows)
        for x in rows:
            x["bar"] = charts.hbar({"failed": x["failed"], "broken": x["broken"]}, hi)
        out.append({"label": k, "rows": rows})
    return out


def overview(
    b: ReportBuilder, runs: list[RunRecord], test_pages: dict[tuple[Any, ...], str]
) -> dict[str, Any]:
    """The overview page's context. ``runs``: the report's runs, newest first."""
    from hillab.report.generate import line_chart

    watched = watched_branches(b.config)
    window = runs[: b.depth]
    window_ids = [r.run_id for r in window]
    finals = Finals(b, [j.job_id for r in window for j in tests_of(r)])
    order = list(reversed(window))  # oldest first, for the trends

    newest = next((r for r in window if tests_of(r)), None)
    newest_ctx = None
    if newest is not None:
        counts = status_counts(tests_of(newest))
        newest_ctx = {
            "run": newest,
            "ref": short_ref(newest.ref),
            "when": stamp(newest.started_at),
            "counts": counts,
            "bar": charts.segmented(counts),
        }

    durations = newest_durations(b, window, finals, test_pages)

    # per run, oldest first: time, retries, flakiness (native jobs)
    per_run = []
    for r in order:
        native = finals.native(tests_of(r))
        ds = [d for j in native if (d := finals.duration.get(j.job_id)) is not None]
        start, end = _when(r.started_at), _when(r.finished_at)
        # an imported run's start and finish are when its files came in, not a run time
        wall = (
            (end - start).total_seconds() * 1000
            if start and end and r.trigger != "import"
            else None
        )
        median = statistics.median(ds) if ds else None
        per_run.append(
            {
                "run_id": r.run_id,
                "commit": r.commit,
                "when": stamp(r.started_at),
                "wall_ms": wall,
                "median_ms": median,
                "wall": fmt_ms(wall),
                "median": fmt_ms(median),
                "jobs": len(native),
                "retried": sum(1 for j in native if j.attempts > 1),
                "retried_pass": sum(1 for j in native if j.retried_pass),
                "flaky": sum(1 for j in native if j.flaky),
            }
        )
    timing = [
        line_chart("Run time, start to finish", "run time", per_run, "wall_ms", _seconds),
        line_chart("Median job (final attempt)", "median job", per_run, "median_ms", _seconds),
    ]
    timing = [c for c in timing if len(c["points"]) >= 2]
    retry_hi = max((max(p["retried"], p["flaky"]) for p in per_run), default=0)
    tips = [f"{p['when']} · {p['run_id'][-8:]}" for p in per_run]
    retries = (
        [
            {
                "title": title,
                "total": sum(p[key] for p in per_run),
                "chart": charts.mini_columns(
                    [p[key] for p in per_run],
                    retry_hi,
                    [f"{t}: {p[key]}" for t, p in zip(tips, per_run, strict=True)],
                    w=480,
                    h=40,
                ),
            }
            for key, title in (
                ("retried", "Needed a retry"),
                ("retried_pass", "Passed only on a retry"),
                ("flaky", "Flaky"),
            )
        ]
        if retry_hi
        else []
    )
    since = min((r.started_at for r in window if r.started_at), default=None)
    return {
        "window": {
            "runs": len(window),
            "depth": b.depth,
            "from": _day(since),
            "to": _day(window[0].started_at) if window else "",
            "emulated": sum(1 for r in window for j in tests_of(r) if j.job_id in finals.emulated),
            "imported": sum(1 for r in window if r.trigger == "import"),
        },
        "watched": watched,
        "latest": latest_by_branch(b, runs, watched),
        "newest": newest_ctx,
        "durations": durations,
        "trend": status_trend(runs, b.depth, watched),
        "causes": causes(b, window),
        "newly_failing": newly_failing(b, set(window_ids), test_pages),
        "most_flaky": most_flaky(b, window_ids, test_pages),
        "stations": stations(b, since) if b.only is None else None,
        "agents": agents(b, since) if b.only is None else None,
        "timing": timing,
        "per_run": per_run,
        "retries": retries,
        "labels": labelled(b, window),
    }
