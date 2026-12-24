"""Static HTML report: runs, tests (history, measurements, attachments), stations, a timeline,
size trends.

Reads only the records and the index, never workers or stations. The report is one folder that
works anywhere: the files its pages link (logs, attachments, traces, repro scripts) are copied
into ``files/`` beside the pages, so it can be served alone, uploaded as a CI artifact or
published to GitHub Pages.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
from collections import Counter
from datetime import datetime
from functools import cache
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from hillab import __version__
from hillab.home import Config, Home
from hillab.records.history import HistoryView, Window, test_history
from hillab.records.index import Index
from hillab.records.models import MeasurementRecord, RunRecord, TestRecord
from hillab.records.writer import ResultsTree
from hillab.report import evidence
from hillab.report.cases import CasePages
from hillab.report.history import history_rows, timeline
from hillab.report.overview import overview, run_charts, short_ref, stamp
from hillab.report.summary import (
    TriageLinks,
    case_causes,
    first_line,
    fmt_bytes,
    fmt_delta,
    read_baseline,
)
from hillab.report.summary import categories as run_categories
from hillab.report.summary import sizes as run_sizes
from hillab.report.tests_page import TestsPage
from hillab.report.trace import traces
from hillab.sched.state import SchedState
from hillab.secrets.redact import Redactor
from hillab.util import hostos
from hillab.util.ci import ci_label, ci_parts
from hillab.util.quantity import parse_unit
from hillab.util.timefmt import iso

TEMPLATES = Path(__file__).parent / "templates"
ASSETS = Path(__file__).parent / "assets"
# DESIGN.md's tokens, fonts, glyphs and logo, as packaged (a test keeps them equal to design/)
DESIGN = Path(__file__).parents[1] / "design"
FONT_URL = re.compile(r'url\("(fonts/[\w.-]+\.woff2)"\)')
SYMBOL = re.compile(r'<symbol id="g-([\w-]+)" viewBox="0 0 16 16">(.*?)</symbol>', re.S)
MAX_RUN_TRACES = 12  # a run page shows the first this many; the test pages have the rest
FILES = "files"  # the copies of the attempt files the pages link, under the report's folder


@cache
def stylesheet() -> str:
    """The report's one stylesheet: the design tokens with their fonts embedded, so a report
    folder opens from disk (or a CI artifact) with nothing fetched, then the report's rules."""

    def embed(m: re.Match[str]) -> str:
        data = base64.b64encode((DESIGN / m[1]).read_bytes()).decode("ascii")
        return f'url("data:font/woff2;base64,{data}")'

    tokens = FONT_URL.sub(embed, (DESIGN / "tokens.css").read_text(encoding="utf-8"))
    return tokens + "\n" + (ASSETS / "report.css").read_text(encoding="utf-8")


@cache
def _glyphs() -> dict[str, str]:
    return dict(SYMBOL.findall((DESIGN / "icons" / "status.svg").read_text(encoding="utf-8")))


def glyph(name: str | None) -> Markup:
    """A status glyph from the design's sprite, inline: a page opened from disk can't reach
    into another file's symbols. Nothing for a name the sprite doesn't have."""
    inner = _glyphs().get(name or "")
    if inner is None:
        return Markup("")
    return Markup('<svg class="g" viewBox="0 0 16 16" aria-hidden="true">{}</svg>').format(
        Markup(inner)
    )


# The header's sections, by the first part of a page's path
SECTIONS = {
    "index": "overview",
    "runs": "runs",
    "tests": "tests",
    "cases": "tests",
    "stations": "stations",
    "equipment": "equipment",
    "timeline": "timeline",
    "trends": "trends",
}


def no_run_page(run_id: str, outcome: str | None, *, auto: bool, dashboard: bool) -> str:
    """What the coordinator answers for a run the report has no page for: one still going, one
    whose page is being written, or none it knows (``outcome`` None)."""
    env = Environment(
        loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"])
    )
    env.globals.update(glyph=glyph)
    live = outcome in ("queued", "running", "awaiting_approval")
    return env.get_template("no_run.html.j2").render(
        root="../",
        section="runs",
        title=f"Run {run_id}",
        lab_pages=True,
        run_id=run_id,
        outcome=outcome,
        live=live,
        wait=outcome is not None and auto,
        dashboard=dashboard,
    )


def live_page(kind: str, id: str) -> str:
    """The dashboard's page for a station or a piece of equipment, as its own script writes it."""
    path = id.replace("/", "~") if kind == "stations" else id.replace("/", "~", 1)
    return f"/ui/{kind}/{quote(path, safe='~:')}"


def slug(*parts: str | None) -> str:
    text = "__".join(p or "-" for p in parts)
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text)


def short_name(name: str, limit: int, windows: int) -> str:
    """``name`` cut to ``limit`` characters plus a short hash when it's longer. On Windows, where
    a whole path has 260, it's cut to ``windows``, hash included."""
    if hostos.WINDOWS:
        limit = windows - 11
        if len(name) <= windows:
            return name
    elif len(name) <= limit:
        return name
    return f"{name[:limit]}-{hashlib.sha1(name.encode()).hexdigest()[:10]}"


def _num(v: float, unit: str) -> str:
    try:
        u = parse_unit(unit)
        return f"{u.from_base(v):.4g}{u.name}"
    except ValueError:
        return f"{v:.4g}{unit}"


def fmt_value(m: MeasurementRecord) -> str:
    unit = m.display_unit or m.unit
    if m.samples is not None:  # a monitor: its range over the phase
        if not m.summary:
            return f"{m.samples} samples"
        s = m.summary
        return (
            f"{_num(s['min'], unit)}..{_num(s['max'], unit)} "
            f"(mean {_num(s['mean'], unit)}, {m.samples} samples)"
        )
    if m.points:  # dimensioned: its range; the points are a table under it
        nums = [p.value for p in m.points if isinstance(p.value, int | float)]
        span = f", {_num(min(nums), unit)}..{_num(max(nums), unit)}" if nums else ""
        return f"{len(m.points)} points{span}"
    v = m.value
    if not isinstance(v, int | float) or isinstance(v, bool):
        return "unset" if v is None else str(v)
    return _num(v, unit)


def fmt_point(m: MeasurementRecord, value: object) -> str:
    """One point of a dimensioned measurement, in its unit."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return "unset" if value is None else str(value)
    return _num(value, m.display_unit or m.unit)


def fmt_bounds(m: MeasurementRecord) -> str:
    parts = []
    for b in m.validators:
        if (
            isinstance(b.value, int | float)
            and not isinstance(b.value, bool)
            and b.op in ("<=", ">=")
        ):
            parts.append(
                f"{b.op} {fmt_value(MeasurementRecord(name='', value=b.value, unit=m.unit, display_unit=m.display_unit))}"
            )
        else:
            parts.append(f"{b.op} {b.value}")
    for b in m.marginal:
        parts.append(
            f"marginal {b.op} {fmt_value(MeasurementRecord(name='', value=b.value, unit=m.unit, display_unit=m.display_unit))}"
        )
    return ", ".join(parts)


def line_chart(
    title: str, metric: str, rows: list[dict[str, Any]], key: str, fmt: Any
) -> dict[str, Any]:
    """A single-series line chart: geometry for the SVG, and a mark per point (its slot of
    the x axis, to hover or focus, and its ``tip`` for the chart's readout line). A row's
    ``meta`` says what the point is; by default its commit and run."""
    w, h, left, right, top, bottom = 560, 200, 64, 16, 20, 24
    vals = [r[key] for r in rows if r.get(key) is not None]
    rows = [r for r in rows if r.get(key) is not None]
    if not vals:
        return {
            "title": title,
            "metric": metric,
            "w": w,
            "h": h,
            "left": left,
            "right": right,
            "top": top,
            "bottom": bottom,
            "grid": [],
            "points": [],
            "polyline": "",
        }
    lo, hi = min(vals), max(vals)
    if lo == hi:
        pad = max(abs(lo) * 0.01, 1.0)
        lo, hi = lo - pad, hi + pad
    else:
        pad = (hi - lo) * 0.15
        lo, hi = lo - pad, hi + pad
    if min(vals) >= 0:  # a duration or a count: the padding never takes the axis below zero
        lo = max(lo, 0.0)
    plot_w, plot_h = w - left - right, h - top - bottom

    def x_of(i: int) -> float:
        return left + (plot_w * i / (len(rows) - 1) if len(rows) > 1 else plot_w / 2)

    def y_of(v: float) -> float:
        return top + plot_h * (1 - (v - lo) / (hi - lo))

    xs = [x_of(i) for i in range(len(rows))]
    # each point owns the x axis up to halfway to its neighbours
    edges = [left, *((a + b) / 2 for a, b in pairwise(xs)), w - right]
    points = []
    for i, r in enumerate(rows):
        commit = (r.get("commit") or "")[:10]
        meta = r.get("meta") or " · ".join(x for x in (commit, r.get("run_id")) if x)
        label = fmt(r[key])
        points.append(
            {
                "x": round(xs[i], 1),
                "y": round(y_of(r[key]), 1),
                "hit_x": round(edges[i], 1),
                "hit_w": round(edges[i + 1] - edges[i], 1),
                "label": label,
                "tip": f"{label} · {meta}" if meta else label,
                "run_id": r.get("run_id"),
                "commit": commit,
            }
        )
    grid = []
    for k in range(4):
        v = lo + (hi - lo) * k / 3
        grid.append({"y": round(y_of(v), 1), "label": fmt(v)})
    return {
        "title": title,
        "metric": metric,
        "w": w,
        "h": h,
        "left": left,
        "right": right,
        "top": top,
        "bottom": bottom,
        "grid": grid,
        "points": points,
        "polyline": " ".join(f"{p['x']},{p['y']}" for p in points),
    }


def flaky_trend(
    rows: list[dict[str, Any]], title: str = "Flaky rate by week"
) -> dict[str, Any] | None:
    """The flaky rate by week (decision 0024: stored verdicts), oldest first, with each week's
    numbers (``weeks``) for the table under it; None under two weeks. ``rows``: a series'
    rows, newest first."""
    weeks: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if r["status"] not in ("passed", "failed") or not r.get("started_at"):
            continue
        try:
            when = datetime.fromisoformat(r["started_at"].replace("Z", "+00:00"))
        except ValueError:
            continue
        y, w, _ = when.isocalendar()
        weeks.setdefault(f"{y}-W{w:02d}", []).append(r)
    if len(weeks) < 2:
        return None
    table = []
    for k, rs in sorted(weeks.items()):
        flaky = sum(1 for r in rs if r["flaky"])
        retried = sum(1 for r in rs if r.get("retried_pass"))
        table.append(
            {
                "week": k,
                "runs": len(rs),
                "flaky": flaky,
                "retried_pass": retried,
                "rate": 100 * flaky / len(rs),
                "meta": f"week {k}: {len(rs)} run{'s' if len(rs) != 1 else ''}, {flaky} flaky,"
                f" {retried} passed on retry",
            }
        )
    chart = line_chart(title, "flaky", table, "rate", _pct)
    chart["weeks"] = [{**t, "rate": _pct(t["rate"])} for t in table]
    return chart


def _pct(v: float) -> str:
    return f"{v:.0f}%"


def _fmt_number(value: float, unit: str, display_unit: str | None) -> str:
    return fmt_value(
        MeasurementRecord(name="", value=value, unit=unit, display_unit=display_unit or unit)
    )


def _bytes_fmt_for(rows: list[dict[str, Any]], key: str) -> Any:
    """Exact bytes when the series moves by less than a few KiB, so axis labels stay distinct."""
    vals = [r[key] for r in rows if r.get(key) is not None]
    if vals and max(vals) - min(vals) < 4096:
        return lambda v: f"{v:,.0f} B"
    return _short_bytes


def _short_bytes(v: float) -> str:
    if abs(v) >= 1024 * 1024:
        return f"{v / 1024 / 1024:.2f} MiB"
    if abs(v) >= 1024:
        return f"{v / 1024:.1f} KiB"
    return f"{v:.0f} B"


def default_out(home: Home, config: Config) -> Path:
    """Where ``report.auto`` builds the report, and what the coordinator serves at /report."""
    return Path(config.report.out).expanduser() if config.report.out else home.report_dir


class ReportBuilder:
    """``project``: a report of that project's runs only (its runs, tests, timeline and size
    trends; no stations or equipment pages, which are the lab's). None: everything."""

    def __init__(
        self, home: Home, index: Index, config: Config, out: Path, project: str | None = None
    ):
        self.home = home
        self.only = project
        self.index = index
        self.state = SchedState(index)
        self.config = config
        self.out = out
        self.tree = ResultsTree(home.results)
        self.env = Environment(
            loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"])
        )
        self.env.globals.update(
            fmt=fmt_value,
            fmt_point=fmt_point,
            bounds=fmt_bounds,
            slug=slug,
            live_page=live_page,
            glyph=glyph,
            ci_label=ci_label,
            ci_parts=ci_parts,
            generated=iso(),
            version=__version__,
            lab_pages=project is None,  # the stations and equipment pages: the whole lab's
            only_project=project,
            scrub=evidence.scrub,  # a record's message, without HIL Lab's tokens
            first_line=first_line,  # a message in a table: a JUnit one has its traceback after
        )
        self.depth = config.report.history
        self.triage = TriageLinks(home.triage)
        self.links = self.triage.load()
        self._repos: dict[str | None, list[str | None]] | None = None
        # a series' last runs are the same on every run page that shows one of its jobs
        self._history: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        self.copied: set[Path] = set()  # files/ this build links: the rest is pruned
        self.pages: set[Path] = set()  # runs/ and tests/ pages this build wrote
        self.cases = CasePages(self)  # the case pages (report/cases.py)

    def write(self, rel: str, template: str, **ctx: Any) -> None:
        path = self.out / rel
        self.pages.add(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        root = "../" * rel.count("/")
        section = SECTIONS.get(rel.split("/")[0].removesuffix(".html"))
        html = self.env.get_template(template).render(root=root, section=section, **ctx)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(html, encoding="utf-8")
        tmp.replace(path)

    def project(self, repo: str | None) -> str | None:
        """A run's policy project (from its repo, never the plan's name)."""
        return self.config.project_of(repo)

    def repos(self, project: str | None) -> list[str | None]:
        if self._repos is None:
            self._repos = {}
            for r in [*self.index.distinct_repos(), None]:
                self._repos.setdefault(self.project(r), []).append(r)
        return self._repos.get(project, [])

    def history(
        self,
        project: str | None,
        kind: str,
        ident: str | None,
        variant: str | None,
        target: str | None,
    ) -> list[dict[str, Any]]:
        """One job key's last runs in its project, oldest first. Asked once per series in a
        build: every run page with a job of the series shows the same strip."""
        key = (project, kind, ident, variant, target)
        if key in self._history:
            return self._history[key]
        rows = self.index.history_jobs(
            kind=kind,
            test_id=ident,
            variant=variant,
            target=target,
            repos=self.repos(project),
            per_series=self.depth,
        )
        rows = [r for r in rows if r["variant"] == variant and r["target"] == target]
        self._history[key] = list(reversed(rows[: self.depth]))
        return self._history[key]

    def latest_record(self, run_id: str, job_id: str) -> TestRecord | None:
        attempts = sorted(
            (self.tree.job_dir(run_id, job_id) / "attempts").glob("*/record.json"),
            key=lambda p: int(p.parent.name),
        )
        return self.tree.read_record(attempts[-1]) if attempts else None

    def flaky_note(self, history: list[dict[str, Any]]) -> str | None:
        """What the stored verdicts say (decision 0024: judged when each job ended, not
        here): how many of these runs were flaky, how many passed only on a retry, and where
        the failures were if they cluster on one station. ``history``: a series' rows."""
        flaky = sum(1 for h in history if h["flaky"])
        if not flaky:
            return None
        decided = sum(1 for h in history if h["status"] in ("passed", "failed"))
        note = (
            f"flaky in {flaky} of the last {decided} decided runs ({flaky / max(1, decided):.0%}):"
            " it passed and failed on the same commit"
        )
        retried = sum(1 for h in history if h.get("retried_pass"))
        if retried:
            note += f"; {retried} passed only on a retry"
        stations_failed: Counter[str] = Counter()
        stations_passed: set[str] = set()
        for h in history:
            if h["status"] == "failed" and h["station"]:
                stations_failed[h["station"]] += 1
            if h["status"] == "passed" and h["station"]:
                stations_passed.add(h["station"])
        if len(stations_failed) == 1 and stations_passed - set(stations_failed):
            note += f"; failures cluster on {next(iter(stations_failed))}: likely a station problem"
        return note

    def attempts_of(self, run_id: str, job_id: str) -> list[TestRecord]:
        """Every attempt of a job, oldest first."""
        paths = sorted(
            (self.tree.job_dir(run_id, job_id) / "attempts").glob("*/record.json"),
            key=lambda p: int(p.parent.name),
        )
        out = []
        for p in paths:
            try:
                out.append(self.tree.read_record(p))
            except (OSError, ValueError):
                continue
        return out

    # ------------------------------------------------------------------ files
    def copy(self, src: Path, rel: str) -> bool:
        """Copy ``src`` to ``<out>/files/<rel>`` unless the copy is already there (same
        modification time): ``report.auto`` rebuilds after every run. False: nothing to copy
        (gone, not a regular file).

        The copy goes through the token scrub: HIL Lab's own token and session secrets are
        replaced, as the redaction pass does for an attempt that had secrets. An attempt with
        none, and a job's ``repro.sh``, get no such pass where they're written, and the report
        may be published."""
        dest = self.out / FILES / rel
        self.copied.add(dest)
        try:
            st = src.stat()
        except OSError:
            return False
        try:  # the copy keeps the source's time; its size changes when a token was replaced
            if dest.stat().st_mtime_ns == st.st_mtime_ns:
                return True
        except OSError:
            pass
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        try:
            scrub = Redactor().stream()
            with src.open("rb") as fin, tmp.open("wb") as fout:
                while chunk := fin.read(1 << 20):
                    fout.write(scrub.feed(chunk))
                fout.write(scrub.flush())
            shutil.copymode(src, tmp)
            os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))  # what the next build compares
            tmp.replace(dest)
        except OSError:
            tmp.unlink(missing_ok=True)
            return False
        return True

    def attempt_files(self, run_id: str, job_id: str, attempt: int, names: list[str]) -> str:
        """Copy an attempt's files the pages link into ``files/<run>/<job>/<attempt>/`` and
        return that folder, relative to the report's root. A name that leaves the attempt's
        folder, or a link to somewhere else, is not copied: test code wrote these files, and
        the report may be published."""
        adir = self.tree.attempt_dir(run_id, job_id, attempt)
        rel = f"{run_id}/{job_id}/{attempt}"
        try:
            root = adir.resolve(strict=True)
        except OSError:
            return f"{FILES}/{rel}/"
        for name in dict.fromkeys(names):
            src = adir / name
            if src.is_symlink() or not src.resolve().is_relative_to(root) or not src.is_file():
                continue
            self.copy(src, f"{rel}/{src.relative_to(adir).as_posix()}")
        return f"{FILES}/{rel}/"

    def repro_file(self, run_id: str, job_id: str) -> str | None:
        """A job's ``repro.sh``, copied beside its attempts; its path from the report's root."""
        src = self.tree.job_dir(run_id, job_id) / "repro.sh"
        if src.is_symlink() or not src.is_file():
            return None
        rel = f"{run_id}/{job_id}/repro.sh"
        return f"{FILES}/{rel}" if self.copy(src, rel) else None

    def prune(self) -> None:
        """Remove what no page links any more: copies under files/ (an attempt no longer
        shown, a run that was deleted) and pages of runs and tests this build didn't write."""
        files = self.out / FILES
        if files.is_dir():
            for path in sorted(files.rglob("*"), reverse=True):  # children before parents
                if path.is_dir():
                    if not any(path.iterdir()):
                        path.rmdir()
                elif path not in self.copied:
                    path.unlink(missing_ok=True)
        for folder in ("runs", "tests"):
            for old in (self.out / folder).glob("*.html"):
                if old not in self.pages:
                    old.unlink(missing_ok=True)

    # ------------------------------------------------------------------ pages
    def write_assets(self) -> None:
        """assets/: the stylesheet every page links, and the logo."""
        assets = self.out / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        tmp = assets / "report.css.tmp"
        tmp.write_text(stylesheet(), encoding="utf-8")
        tmp.replace(assets / "report.css")
        for name in ("hillab-wordmark.svg", "favicon.svg"):
            shutil.copyfile(DESIGN / "logo" / name, assets / name)

    def build(self) -> Path:
        self.out.mkdir(parents=True, exist_ok=True)
        self.write_assets()
        runs: list[RunRecord] = []
        for run_id in sorted(self.tree.run_ids(), reverse=True):
            try:
                run = self.tree.read_run(run_id)
            except Exception:
                continue
            if self.only is None or self.project(run.repo) == self.only:
                runs.append(run)
        self.write(
            "runs.html",
            "runs.html.j2",
            title="Runs",
            runs=runs,
            # the policy project, as on the overview and in --project; a run's own project
            # field is its plan's name
            projects={r.run_id: self.project(r.repo) for r in runs},
            stamp=stamp,
            short_ref=short_ref,
        )
        test_pages = self.build_tests()
        self.write(
            "index.html", "index.html.j2", title="Overview", **overview(self, runs, test_pages)
        )
        for run in runs:
            self.build_run(run, test_pages)
        if self.only is None:
            self.build_stations()
            self.build_equipment()
        else:  # the lab's pages: not in one project's report, not even from an earlier build
            for name in ("stations", "equipment"):
                (self.out / f"{name}.html").unlink(missing_ok=True)
                shutil.rmtree(self.out / name, ignore_errors=True)
        self.build_timeline()
        self.build_trends()
        self.prune()
        self.cases.prune()
        return self.out / "index.html"

    def build_run(self, run: RunRecord, test_pages: dict[tuple[Any, ...], str]) -> None:
        counts = Counter(j.status for j in run.jobs if j.kind == "test")
        project = self.project(run.repo)
        jobs = []
        run_traces = []
        for j in run.jobs:
            ident = j.test_id if j.kind == "test" else j.build_id
            label = f"{j.test_id}:{j.variant}" if j.kind == "test" else f"build {j.build_id}"
            hist = self.history(project, j.kind, ident, j.variant, j.target)
            if j.kind == "test" and len(run_traces) < MAX_RUN_TRACES:
                rec = self.latest_record(run.run_id, j.job_id)
                if rec is not None:
                    adir = self.tree.attempt_dir(run.run_id, j.job_id, rec.attempt)
                    found = traces(rec, adir, "")[: MAX_RUN_TRACES - len(run_traces)]
                    folder = self.attempt_files(
                        run.run_id, j.job_id, rec.attempt, [c["href"] for c in found]
                    )
                    for c in found:
                        run_traces.append(
                            {
                                **c,
                                "href": f"../{folder}{c['href']}",
                                "job": label,
                                "status": j.status,
                            }
                        )
            jobs.append(
                {
                    **j.model_dump(),
                    "label": label + (f" @ {j.target}" if j.target else ""),
                    "page": test_pages.get((project, j.kind, ident, j.variant, j.target)),
                    "station_page": f"stations/{slug(j.station_id)}.html"
                    if j.station_id and self.only is None
                    else None,
                    "history": hist,
                    "known": self.triage.lookup(self.links, j, None)
                    if j.status in ("failed", "broken")
                    else None,
                }
            )
        built = self.built_with(run)
        sizes = [
            {
                "label": s.label,
                "rom": fmt_bytes(s.rom),
                "ram": fmt_bytes(s.ram),
                "drom": fmt_delta(s.rom, s.base_rom),
                "dram": fmt_delta(s.ram, s.base_ram),
            }
            for s in run_sizes(self.tree, run, read_baseline(self.tree, run))
        ]
        self.write(
            f"runs/{run.run_id}.html",
            "run.html.j2",
            title=f"Run {run.run_id}",
            run=run,
            counts=counts,
            jobs=jobs,
            # an imported run has no diagnoses: its failures go by their messages instead
            categories=[] if run.trigger == "import" else run_categories(run, self.links),
            causes=case_causes(self.tree, run) if run.trigger == "import" else [],
            sizes=sizes,
            traces=run_traces,
            built=built,
            charts=run_charts(self, run, test_pages),
        )

    def built_with(self, run: RunRecord) -> dict[str, Any] | None:
        """What the run's "Built and ran with" card shows: its provenance as recorded, and the
        stations and agents its jobs' last attempts used. None when there is nothing to show."""
        try:
            prov = self.tree.read_provenance(run.run_id)
        except (OSError, ValueError):
            prov = None
        stations = sorted({j.station_id for j in run.jobs if j.station_id})
        agents: set[str] = set()
        for j in run.jobs:
            if j.attempts:
                try:
                    rec = self.latest_record(run.run_id, j.job_id)
                except (OSError, ValueError):
                    continue
                for key in ("agent", "worker"):
                    if rec is not None and isinstance(rec.environment.get(key), str):
                        agents.add(rec.environment[key])
        if prov is None and not stations and not agents:
            return None
        envs = sorted((prov.environments if prov else {}).values(), key=lambda e: (e.kind, e.key))
        summary = [
            *([(prov.commit or "")[:10]] if prov and prov.commit else []),
            *([prov.toolchain] if prov and prov.toolchain else []),
            *(f"{e.kind} {e.wanted}" if e.wanted else e.kind for e in envs),
            *([f"{len(stations)} station{'s' * (len(stations) != 1)}"] if stations else []),
            *([f"{len(agents)} agent{'s' * (len(agents) != 1)}"] if agents else []),
        ]
        return {
            "prov": prov,
            "environments": envs,
            "flags": {b: f for b, f in (prov.build_flags if prov else {}).items() if f},
            "stations": [
                {"id": s, "page": f"stations/{slug(s)}.html" if self.only is None else None}
                for s in stations
            ],
            "agents": sorted(agents),
            "summary": summary,
        }

    def build_tests(self) -> dict[tuple[Any, ...], str]:
        """A page per test series: (project, test, variant, target), the project being the
        policy project of the runs' repo (decision 0017, section 4.2)."""
        pages: dict[tuple[Any, ...], str] = {}
        listing = TestsPage(self.tree)
        tests = sorted(
            {
                k["test_id"]
                for k in self.index.history_keys()
                if k["kind"] == "test" and k["test_id"]
            }
        )
        for ident in tests:
            case_series = self.cases.series(ident)
            got = test_history(
                self.index,
                self.config,
                ident,
                Window(limit=self.depth),
                HistoryView.ALL,
                measurement_cap=None,
            )
            for series in got["series"]:
                if self.only is not None and series["project"] != self.only:
                    continue
                page, row = self.build_test(
                    ident,
                    series,
                    case_series.get((series["project"], series["variant"], series["target"])),
                )
                key = (series["project"], "test", ident, series["variant"], series["target"])
                pages[key] = page
                listing.add(ident, series, page, row["labels"])
        self.write("tests.html", "tests.html.j2", title="Tests", **listing.context(_glyphs()))
        return pages

    def build_test(
        self, ident: str, series: dict[str, Any], case_series: dict[str, Any] | None = None
    ) -> tuple[str, dict[str, Any]]:
        project, variant, target = series["project"], series["variant"], series["target"]
        page = f"tests/{short_name(slug(ident, variant, target, project), 200, 60)}.html"
        newest = series["rows"]
        hist = list(reversed(newest))  # oldest first, as the strips show it
        last = newest[0]
        latest = self.latest_record(last["run_id"], last["job_id"])
        units = {m["name"]: m for m in series["measurements"]}
        charts = []
        if latest is not None:
            for p in latest.phases:
                for m in p.measurements:
                    if not isinstance(m.value, int | float) or isinstance(m.value, bool):
                        continue
                    name = f"{p.name}.{m.name}"
                    points = [
                        {"run_id": r["run_id"], "commit": r["commit"], "value": r["values"][name]}
                        for r in hist
                        if name in r["values"]
                    ]
                    if len(points) < 2 or name not in units:
                        continue
                    unit = m.display_unit or m.unit

                    def f(v: float, unit: str = unit, base: str = m.unit) -> str:
                        return fmt_value(
                            MeasurementRecord(name="", value=v, unit=base, display_unit=unit)
                        )

                    charts.append(line_chart(name, m.name, points, "value", f))
        th = history_rows(series, _fmt_number)
        # flakiness over native runs: emulation's timing can fail a test natives pass
        native = [r for r in newest if not r["emulated"]]
        apart = len(native) < len(newest)  # the charts say the emulated runs are left out
        flaky = self.flaky_note(native)
        trend = flaky_trend(
            native, "Flaky rate by week (emulated runs left out)" if apart else "Flaky rate by week"
        )
        if trend is not None:
            charts.append(trend)
        run_id, job_id = last["run_id"], last["job_id"]
        earlier = []
        if latest is not None:
            for a in self.attempts_of(run_id, job_id):
                if a.attempt == latest.attempt:
                    continue
                folder = self.attempt_files(run_id, job_id, a.attempt, a.attachments)
                earlier.append({"rec": a, "href": f"../{folder}"})
        label = f"{ident}:{variant}" + (f" @ {target}" if target else "")
        leaves = [leaf for c in latest.cases for leaf in c.leaves()] if latest else []
        repro = self.repro_file(run_id, job_id)
        attach_root = ""
        test_traces: list[dict[str, Any]] = []
        shown: dict[str, Any] = {}
        if latest is not None:
            linked = [*latest.attachments, *(a for p in latest.phases for a in p.attachments)]
            folder = self.attempt_files(run_id, job_id, latest.attempt, linked)
            attach_root = "../" + folder
            test_traces = traces(
                latest, self.tree.attempt_dir(run_id, job_id, latest.attempt), attach_root
            )
            drawn = [c["href"].removeprefix(attach_root) for c in test_traces]
            shown = evidence.page_evidence(self.out, folder, latest, attach_root, drawn)
        passes = [
            {"run_id": r["run_id"], "commit": r["commit"], "ms": r["duration_ms"]}
            for r in reversed(native)
            if r["status"] == "passed" and r["duration_ms"] is not None
        ]
        if len(passes) >= 2:  # one pass is a dot on an empty axis, not a trend
            charts.insert(
                0,
                line_chart(
                    "Duration (final attempt, emulated runs left out)"
                    if apart
                    else "Duration (final attempt)",
                    "duration",
                    passes,
                    "ms",
                    lambda v: f"{v / 1000:.4g} s",
                ),
            )
        self.write(
            page,
            "test.html.j2",
            th=th,
            title=label + (f" · {project}" if project else ""),
            key={"label": label, "project": project, "plan": series["plan"]},
            history=hist,
            flaky_note=flaky,
            labels=latest.labels if latest else {},
            latest=latest,
            charts=charts,
            leaves=leaves,
            earlier=earlier,
            repro=f"../{repro}" if repro else None,
            attach_root=attach_root,
            traces=test_traces,
            evidence=shown,
            phase_tree=evidence.phase_tree(latest.phases) if latest else [],
            case_links=self.cases.build(case_series, label, page),
        )
        return page, {
            "label": label,
            "project": project,
            "page": page,
            "latest": last["status"],
            "history": hist,
            "flaky": bool(flaky),
            "owner": (latest.labels.get("owner") if latest else None),
            "labels": latest.labels if latest else {},
        }

    def build_stations(self) -> None:
        states = self.state.station_states()
        held = self.on_hold()
        rows = []
        for sid, st in sorted(states.items()):
            events = self.state.station_events(sid, limit=100)
            page = f"stations/{slug(sid)}.html"
            info = {
                "id": sid,
                "state": st["state"],
                "health": st["health"] or 0.0,
                "jobs_seen": st["jobs_seen"] or 0,
                "page": page,
                "last_event": f"{events[0]['kind']} {events[0]['at']}" if events else "",
                "on_hold": (
                    {
                        "id": held[sid][0],
                        "state": held[sid][1],
                        "page": f"equipment/{slug(held[sid][0])}.html",
                    }
                    if sid in held
                    else None
                ),
            }
            rows.append(info)
            self.write(page, "station.html.j2", title=f"Station {sid}", s=info, events=events)
        self.write("stations.html", "stations.html.j2", title="Stations", stations=rows)
        pages = {self.out / r["page"] for r in rows}
        for old in (self.out / "stations").glob("*.html"):
            if old not in pages:  # a forgotten station's
                old.unlink(missing_ok=True)

    def equipment(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        """Shared equipment (decision 0039): each piece the agents and the coordinator last
        reported, and each piece's state, by id."""
        from hillab.remote.registry import read_equipment
        from hillab.sched.equipment import LOCAL, lab_pieces, read_local, read_states

        root = self.home.root / "equipment"
        states = read_states(root)
        reported = read_equipment(self.home.root / "agents")
        if local := read_local(root):  # the coordinator's own stations'
            reported[LOCAL] = local
        pieces = {p["id"]: p for p in lab_pieces(reported)}
        for pid in states:  # known only from its state: what's known of it
            pieces.setdefault(pid, {"id": pid, "stations": [], "behind": None, "name": None})
        return pieces, states

    def on_hold(self) -> dict[str, tuple[str, str]]:
        """Stations behind equipment that's quarantined or drained: (piece, its state)."""
        pieces, states = self.equipment()
        out: dict[str, tuple[str, str]] = {}
        for pid, p in sorted(pieces.items()):
            state = states.get(pid, {}).get("state", "ready")
            if state in ("quarantined", "drained"):
                for sid in p.get("stations") or []:
                    out.setdefault(sid, (pid, state))
        return out

    def build_equipment(self) -> None:
        """Each piece: its state, the stations behind it, the ports below it, and its history
        (faults by station, requalifications)."""
        from hillab.sched.equipment import read_events

        root = self.home.root / "equipment"
        pieces, states = self.equipment()
        page_of = {pid: f"equipment/{slug(pid)}.html" for pid in pieces}
        order = ["quarantined", "drained", "suspect", "ready"]
        rows = []
        for pid, p in pieces.items():
            st = states.get(pid, {})
            events = list(reversed(read_events(root, pid, limit=100)))
            info = {
                "id": pid,
                "name": p.get("name"),
                "behind": p.get("behind"),
                "behind_page": page_of.get(p.get("behind") or ""),
                "below": [
                    {"id": q, "page": page_of[q], "state": states.get(q, {}).get("state", "ready")}
                    for q, c in sorted(pieces.items())
                    if c.get("behind") == pid
                ],
                "state": st.get("state", "ready"),
                "detail": st.get("detail", ""),
                "stations": [
                    {"id": s, "page": f"stations/{slug(s)}.html"} for s in p.get("stations") or []
                ],
                "faults": sum(1 for e in events if e["kind"] == "fault"),
                "page": page_of[pid],
            }
            for e in events:
                if e.get("station"):
                    e["station_page"] = f"stations/{slug(e['station'])}.html"
            rows.append(info)
            self.write(
                info["page"], "piece.html.j2", title=f"Equipment {pid}", p=info, events=events
            )
        # what's out first, then the tree's order (a hub before its ports)
        rows.sort(key=lambda r: (order.index(r["state"]) if r["state"] in order else 9, r["id"]))
        self.write("equipment.html", "equipment.html.j2", title="Equipment", pieces=rows)
        keep = {self.out / r["page"] for r in rows}
        for old in (self.out / "equipment").glob("*.html"):
            if old not in keep:
                old.unlink(missing_ok=True)

    def build_timeline(self) -> None:
        self.write(
            "timeline.html",
            "timeline.html.j2",
            title="Timeline",
            sessions=timeline(self.index, config=self.config, project=self.only),
        )

    def build_trends(self) -> None:
        trends = []
        seen = set()
        for key in self.index.history_keys():
            if key["kind"] != "build" or not key["target"]:
                continue
            k = (key["build_id"], key["target"])
            if k in seen:
                continue
            seen.add(k)
            rows = self.index.artifact_sizes(
                key["build_id"],
                key["target"],
                limit=self.depth,
                repos=None if self.only is None else self.repos(self.only),
            )
            if not rows:
                continue
            trends.append(
                {
                    "label": f"{key['build_id']} @ {key['target']}",
                    "charts": [
                        line_chart(
                            "ROM", "ROM", rows, "rom_bytes", _bytes_fmt_for(rows, "rom_bytes")
                        ),
                        line_chart(
                            "RAM", "RAM", rows, "ram_bytes", _bytes_fmt_for(rows, "ram_bytes")
                        ),
                    ],
                }
            )
        trends.sort(key=lambda t: t["label"])
        self.write("trends.html", "trends.html.j2", title="Size trends", trends=trends)


def generate(
    home: Home,
    index: Index,
    config: Config,
    out: Path | None = None,
    project: str | None = None,
) -> Path:
    """Build the report into ``out`` (default ``<home>/report``); its index page's path.
    ``project``: that project's runs only."""
    return ReportBuilder(home, index, config, out or home.report_dir, project=project).build()
