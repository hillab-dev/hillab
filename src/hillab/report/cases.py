"""The report's case pages: one per case path inside a test series (a pytest test, a Twister
case, a subtest), with its own history, durations, messages and the attempts that ran it.

A suite can have hundreds of cases, so past :data:`ALL_PAGES` cases in a series only the ones
worth a look get a page: failed, broken, flaky, passed on a retry, or changed status in the
window. The test page's Cases table still lists every case with its history strip.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import TYPE_CHECKING, Any

from hillab.records.history import HistoryView, Window, series_case_rows
from hillab.records.models import CaseRecord, TestRecord
from hillab.report import evidence
from hillab.report.history import fmt_ms
from hillab.util import hostos

if TYPE_CHECKING:
    from hillab.report.generate import ReportBuilder

FOLDER = "cases"
ALL_PAGES = 100  # a series with at most this many cases gets a page for each
MESSAGES = 8  # the last messages a case page shows


def started(at: str | None) -> str:
    """A start time as the test page shows it: local, to the second."""
    try:
        return (
            datetime.fromisoformat((at or "").replace("Z", "+00:00"))
            .astimezone()
            .strftime("%b %d %H:%M:%S")
        )
    except ValueError:
        return ""


def notable(case: dict[str, Any]) -> bool:
    """A case worth its own page in a big suite: it failed, broke, was flaky or passed only
    on a retry in the window, or its status changed."""
    sm = case["summary"]
    statuses = {r["status"] for r in case["rows"]}
    return bool(
        sm["failed"] or sm["broken"] or sm["flaky"] or sm["retried_pass"] or len(statuses) > 1
    )


def page_name(path: str, used: set[str]) -> str:
    """A case page's file name: its path made safe, with a short hash when that is long or
    another path of the series made the same name."""
    from hillab.report.generate import slug

    name = slug(path)
    limit = 39 if hostos.WINDOWS else 100  # a whole path has 260 characters there
    if len(name) > limit or name in used:
        name = f"{name[:limit]}-{hashlib.sha1(path.encode()).hexdigest()[:10]}"
    used.add(name)
    return name


def leaf_of(rec: TestRecord, path: str) -> CaseRecord | None:
    for c in rec.cases:
        for p, leaf in c.leaves():
            if p == path:
                return leaf
    return None


class CasePages:
    """Builds the case pages of each series and says which the test page links."""

    def __init__(self, builder: ReportBuilder):
        self.b = builder
        self.records: dict[tuple[str, str, int], TestRecord | None] = {}
        self.counts: dict[str, int] = {"cases": 0, "pages": 0}

    def series(self, ident: str) -> dict[tuple[Any, ...], dict[str, Any]]:
        got = series_case_rows(
            self.b.index,
            self.b.config,
            self.b.tree,
            ident,
            Window(limit=self.b.depth),
            HistoryView.ALL,
        )
        return {(s["project"], s["variant"], s["target"]): s for s in got}

    def record(self, run_id: str, job_id: str, n: int) -> TestRecord | None:
        key = (run_id, job_id, n)
        if key not in self.records:
            if len(self.records) > 8:
                self.records.clear()
            path = self.b.tree.attempt_dir(run_id, job_id, n) / "record.json"
            try:
                self.records[key] = self.b.tree.read_record(path)
            except (OSError, ValueError):
                self.records[key] = None
        return self.records[key]

    def build(
        self, series: dict[str, Any] | None, label: str, test_page: str
    ) -> dict[str, dict[str, Any]]:
        """Write the series' case pages; per case path, what the test page shows of it: its
        ``history`` (oldest first) and its ``page`` (None when it has none)."""
        if not series:
            return {}
        cases = series["cases"]
        every = len(cases) <= ALL_PAGES
        folder = f"{FOLDER}/{test_page.removeprefix('tests/').removesuffix('.html')}"
        used: set[str] = set()
        out: dict[str, dict[str, Any]] = {}
        for case in cases:
            page = None
            if every or notable(case):
                page = f"{folder}/{page_name(case['path'], used)}.html"
                self.write(case, series, label, test_page, page, len(cases), every)
            out[case["path"]] = {"page": page, "history": list(reversed(case["rows"]))}
        self.counts["cases"] += len(cases)
        self.counts["pages"] += sum(1 for v in out.values() if v["page"])
        return out

    def prune(self) -> None:
        """Remove case pages this build didn't write (a case gone from its test, a series
        gone, a case that no longer earns a page), and the folders left empty."""
        top = self.b.out / FOLDER
        if not top.is_dir():
            return
        for p in sorted(top.rglob("*"), reverse=True):  # children before parents
            if p.is_dir():
                if not any(p.iterdir()):
                    p.rmdir()
            elif p not in self.b.pages:
                p.unlink(missing_ok=True)
        if not any(top.iterdir()):
            top.rmdir()

    def write(
        self,
        case: dict[str, Any],
        series: dict[str, Any],
        label: str,
        test_page: str,
        page: str,
        total: int,
        every: bool,
    ) -> None:
        from hillab.report.generate import line_chart

        root = "../" * page.count("/")
        path, rows = case["path"], case["rows"]
        sm = case["summary"]
        decided = sm["passed"] + sm["failed"]
        native = [r for r in rows if not r["emulated"]]
        passes = [
            {"run_id": r["run_id"], "commit": r["commit"], "ms": r["duration_ms"]}
            for r in reversed(native)
            if r["status"] == "passed" and r["duration_ms"] is not None
        ]
        chart = (
            line_chart("Duration of its passes", "duration", passes, "ms", fmt_ms)
            if len(passes) >= 2
            else None
        )
        messages = [
            {**r, "text": evidence.scrub(r["message"]), "started": started(r["started_at"])}
            for r in rows
            if r["message"] and r["status"] != "passed"
        ][:MESSAGES]
        last = rows[0]
        n = last["tries"][-1]["n"]
        rec = self.record(last["run_id"], last["job_id"], n)
        logs, span, files = [], None, None
        if rec is not None:
            leaf = leaf_of(rec, path)
            names = evidence.logs_of(rec)
            linked = [*names, *(leaf.attachments if leaf else [])]
            folder = self.b.attempt_files(last["run_id"], last["job_id"], n, linked)
            span = evidence.case_span(rec, path)
            for name in names:
                copy, href = self.b.out / folder / name, root + folder + name
                got = evidence.log_slice(copy, name, href, *span) if span else None
                if got is not None:
                    logs.append(got)
            if not logs:
                span = None
                logs = [
                    v
                    for name in names
                    if (
                        v := evidence.log_tail(
                            self.b.out / folder / name, name, root + folder + name
                        )
                    )
                ]
            if leaf and leaf.attachments:
                files = evidence.attachments(
                    self.b.out, folder, leaf.attachments, root + folder, set(names)
                )
        name = path.rsplit("/", 1)[-1]
        self.b.write(
            page,
            "case.html.j2",
            title=f"{name} · {label}",
            case={"path": path, "name": name, "group": path[: -len(name)].rstrip("/")},
            test={"label": label, "page": root + test_page, "project": series["project"]},
            history=list(reversed(rows)),
            summary={
                **sm,
                "decided": decided,
                "pass_rate": f"{sm['pass_rate']:.0%}" if sm["pass_rate"] is not None else "",
                "median": fmt_ms((sm.get("duration_ms") or {}).get("median")),
                "absent": series["runs"] - len(rows),
            },
            chart=chart,
            messages=messages,
            rows=[
                {
                    **r,
                    "duration": fmt_ms(r["duration_ms"]),
                    "commit": (r["commit"] or "")[:10],
                    "started": started(r["started_at"]),
                }
                for r in rows
            ],
            latest={**last, "attempt": n, "text": evidence.scrub(last["message"])},
            logs=logs,
            span=span,
            files=files,
            capped=None if every else total,
        )
