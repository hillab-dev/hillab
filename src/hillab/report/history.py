"""The report's history pages and timeline: what ``records.history`` returns, formatted, and
laid out as SVG (sessions, lanes, bars and bands).

Both read only the index (attempts, jobs, runs, measurements, diagnoses, station events), so
they cost nothing at run time and work on any results tree the index was rebuilt from.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from hillab.records.history import repos_of
from hillab.records.index import Index
from hillab.util.timefmt import iso

SESSION_GAP = timedelta(minutes=30)  # a quieter gap than this starts a new timeline session
MAX_SESSIONS = 6
MAX_MEASUREMENT_COLUMNS = 4


def _when(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def fmt_ms(ms: float | None) -> str:
    if ms is None:
        return ""
    s = ms / 1000
    if s < 60:
        return f"{s:.1f} s"
    m, s = divmod(round(s), 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


def _local(dt: datetime) -> str:
    return dt.astimezone().strftime("%b %d %H:%M:%S")


# ------------------------------------------------------------------ test history
def history_rows(series: dict[str, Any], fmt_measurement: Any) -> dict[str, Any]:
    """A test's history series (``records.history.test_history``) for its page: rows (newest
    first) with their times, stations and the final attempt's measurements formatted, and the
    figures as text.

    ``fmt_measurement(value, unit, display_unit)`` formats a numeric measurement.
    """
    meta = series["measurements"][:MAX_MEASUREMENT_COLUMNS]
    columns = [m["name"] for m in meta]
    rows = []
    for r in series["rows"]:
        started = _when(r["started_at"])
        values = r["values"]
        rows.append(
            {
                **r,
                "started": _local(started) if started else "",
                "commit": (r["commit"] or "")[:10],
                "event": r["event"] or "",
                "ref": r["ref"] or "",
                "duration": fmt_ms(r["duration_ms"]),
                "vals": [
                    fmt_measurement(values[m["name"]], m["unit"] or "", m["display_unit"])
                    if m["name"] in values
                    else ""
                    for m in meta
                ],
            }
        )
    sm = series["summary"]
    summary = _formatted(sm)
    if sm.get("emulated"):
        e = _formatted(sm["emulated"])
        summary["emulated"] = {
            k: e[k] for k in ("runs", "passed", "failed", "pass_rate", "retried", "median")
        }
    return {"rows": rows, "columns": columns, "summary": summary}


def _formatted(f: dict[str, Any]) -> dict[str, Any]:
    """The query's figures (numbers) as the report shows them."""
    d = f.get("duration_ms") or {}
    return {
        **{k: f[k] for k in ("runs", "passed", "failed", "broken", "other", "first_try")},
        "retried": f["retried"],
        "flaky": f["flaky"],
        # stored at record time (decision 0024); older figures may lack them
        "flaky_rate": f"{f['flaky_rate']:.0%}" if f.get("flaky_rate") is not None else "",
        "retried_pass": f.get("retried_pass", 0),
        "muted": f.get("muted", 0),
        "flaky_cases": f.get("flaky_cases", []),
        "pass_rate": f"{f['pass_rate']:.0%}" if f["pass_rate"] is not None else "",
        "median": fmt_ms(d.get("median")),
        "slowest": fmt_ms(d.get("max")),
        "fastest": fmt_ms(d.get("min")),
        "emulated": None,
        "stations": [{**st, "median": fmt_ms(st["median_ms"])} for st in f["stations"]],
    }


# ------------------------------------------------------------------ timeline
@dataclass
class _Bar:
    lane: str
    start: datetime
    end: datetime
    attempt: dict[str, Any]


@dataclass
class _Session:
    bars: list[_Bar] = field(default_factory=list)

    @property
    def start(self) -> datetime:
        return min(b.start for b in self.bars)

    @property
    def end(self) -> datetime:
        return max(b.end for b in self.bars)


def _label(a: dict[str, Any]) -> str:
    target = f" @ {a['target']}" if a.get("target") else ""
    if a.get("kind") == "build":
        return f"build {a.get('build') or ''}" + target
    return f"{a.get('test')}:{a.get('variant')}" + target


def _sessions(bars: list[dict[str, Any]]) -> list[_Session]:
    """Attempt bars (``timeline_data``'s) into sessions split at quiet gaps."""
    out = []
    for a in bars:
        start, end = _when(a["start"]), _when(a["end"])
        if start is None or end is None:
            continue
        out.append(_Bar(a["lane"], start, end, a))
    out.sort(key=lambda b: b.start)
    sessions: list[_Session] = []
    for b in out:
        if sessions and b.start - sessions[-1].end <= SESSION_GAP:
            sessions[-1].bars.append(b)
        else:
            sessions.append(_Session([b]))
    return sessions


def _pack(bars: list[_Bar]) -> list[list[_Bar]]:
    """Overlapping bars in one lane (parallel builds) go on separate rows."""
    rows: list[list[_Bar]] = []
    for b in sorted(bars, key=lambda b: b.start):
        for r in rows:
            if r[-1].end <= b.start:
                r.append(b)
                break
        else:
            rows.append([b])
    return rows


def _ticks(start: datetime, span_s: float) -> list[tuple[float, str]]:
    steps = [10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600]
    step = next((s for s in steps if span_s / s <= 8), 43200)
    local = start.astimezone()
    # Round times: a multiple of the step in local time (hours and minutes on the clock).
    offset = local.utcoffset() or timedelta(0)
    wall = local.timestamp() + offset.total_seconds()
    t = datetime.fromtimestamp((int(wall) // step + 1) * step - offset.total_seconds()).astimezone()
    out = []
    while (t - local).total_seconds() <= span_s:
        fmt = "%H:%M:%S" if step < 60 else "%H:%M"
        out.append(((t - local).total_seconds(), t.strftime(fmt)))
        t += timedelta(seconds=step)
    return out


BAND_TITLES = {
    "leased": "leased",
    "resetting": "resetting",
    "held": "held for the run's next job (lease reuse)",
    "restoring": "writing the known-good image back",
    "suspect": "suspect",
    "quarantined": "quarantined",
    "drained": "drained",
}


def timeline(
    index: Index, limit: int = 2000, config: Any = None, project: str | None = None
) -> list[dict[str, Any]]:
    """Recent activity in sessions (newest first), each with SVG geometry for a lane chart:
    attempt bars, and the stations' held, restoring and other state bands behind them.

    Whole and unfiltered (the operator's view) unless ``project`` names one project, whose
    attempts only it then shows: the week up to the newest attempt, at most ``limit``
    attempts, through ``records.history.timeline_data``."""
    from hillab.records.history import HistoryView, Window, timeline_data

    repos = repos_of(index, config, project) if project is not None else None
    newest = index.recent_attempts(1, repos=repos)
    anchor = _when(newest[0]["started_at"]) if newest else None
    if anchor is None:
        return []
    until = anchor + timedelta(days=1)
    window = Window(since=iso(until - timedelta(days=7)), until=iso(until), project=project)
    data = timeline_data(
        index, window, HistoryView.ALL, config=config, max_attempts=limit, now=until
    )
    sessions = _sessions(data["attempts"])
    if data["truncated"] and len(sessions) > 1:
        sessions = sessions[1:]  # the oldest one may be cut off by the limit
    sessions = sessions[-MAX_SESSIONS:]
    bands_by_lane: dict[str, list[tuple[datetime, datetime, dict[str, Any]]]] = {}
    for b in data["bands"]:
        s, e = _when(b["start"]), _when(b["end"])
        if s is not None and e is not None:
            bands_by_lane.setdefault(b["lane"], []).append((s, e, b))
    out = []
    w, left, right, top, row_h, gap = 1100, 240, 16, 26, 18, 6
    for s in reversed(sessions):
        span_s = max((s.end - s.start).total_seconds(), 1.0)
        plot_w = w - left - right

        def x_of(
            t: datetime, s: _Session = s, span_s: float = span_s, plot_w: int = plot_w
        ) -> float:
            return left + plot_w * (t - s.start).total_seconds() / span_s

        by_lane: dict[str, list[_Bar]] = {}
        for b in s.bars:
            by_lane.setdefault(b.lane, []).append(b)
        order = sorted(by_lane, key=lambda k: (k in ("builds", "host", "emulated"), k))
        lanes, bars, bands = [], [], []
        y = top
        for name in order:
            rows = _pack(by_lane[name])
            busy = _busy_s(by_lane[name])
            lane_h = len(rows) * row_h
            held = 0.0
            for bs, be, band in bands_by_lane.get(name, []):
                a, z = max(bs, s.start), min(be, s.end)
                if z <= a or band["state"] == "leased":
                    continue  # a lease is what the bars show
                if band["state"] == "held":
                    held += (z - a).total_seconds()
                x0, x1 = x_of(a), x_of(z)
                bands.append(
                    {
                        "x": round(x0, 1),
                        "y": y,
                        "w": round(max(x1 - x0, 1.0), 1),
                        "h": lane_h,
                        "state": band["state"],
                        "title": f"{name}: {BAND_TITLES.get(band['state'], band['state'])}"
                        + (f" ({band['detail']})" if band.get("detail") else "")
                        + f" · {_local(a)} · {fmt_ms((z - a).total_seconds() * 1000)}",
                    }
                )
            lanes.append(
                {
                    "name": name,
                    "y": y,
                    "h": lane_h,
                    "busy": f"{busy / span_s:.0%}",
                    "held": f"{held / span_s:.0%}" if held else "",
                    "attempts": len(by_lane[name]),
                    "station": name not in ("builds", "host", "emulated"),
                }
            )
            for i, r in enumerate(rows):
                for b in r:
                    a = b.attempt
                    x0, x1 = x_of(b.start), x_of(b.end)
                    bars.append(
                        {
                            "x": round(x0, 1),
                            "y": y + i * row_h + 2,
                            "w": round(max(x1 - x0, 1.5), 1),
                            "h": row_h - 4,
                            "status": a["status"] or "unknown",
                            "run_id": a.get("run_id"),
                            "title": (
                                f"{_label(a)} · attempt {a.get('attempt')} · {a['status']} · "
                                f"{fmt_ms(a.get('duration_ms'))} · {_local(b.start)} · "
                                f"{a.get('run_id')}"
                            ),
                        }
                    )
            y += lane_h + gap
        statuses = Counter(b.attempt["status"] for b in s.bars)
        out.append(
            {
                "w": w,
                "h": y + 18,
                "left": left,
                "right": right,
                "top": top,
                "lanes": lanes,
                "bars": bars,
                "bands": bands,
                "ticks": [
                    {"x": round(left + plot_w * t / span_s, 1), "label": lbl}
                    for t, lbl in _ticks(s.start, span_s)
                ],
                "start": _local(s.start),
                "end": _local(s.end),
                "span": fmt_ms(span_s * 1000),
                "runs": len({b.attempt.get("run_id") for b in s.bars}),
                "attempts": len(s.bars),
                "statuses": dict(statuses.most_common()),
            }
        )
    return out


def _busy_s(bars: list[_Bar]) -> float:
    """Seconds covered by at least one bar (overlaps counted once)."""
    from hillab.records.history import covered_s

    return covered_s((b.start, b.end) for b in bars)
