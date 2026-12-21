"""The report's Tests page: every test series as a tree (project, plan, test, then a row per
variant and target), with counts by status at each level, failing and broken first.

The page works as plain HTML: the tree is nested ``<details>``. A small inline script in the
template adds the filters (status, flaky, muted, owner, severity, a text search) and a second
grouping by target, all over the rows already in the page, with the state in the URL hash.
Each row carries what the filters need as data attributes, so the page stays one file.

Kept small for a lab with a thousand series: a row's history strip is a run of one-letter
cells with no links (the test's own page has the strip with a link per run), and the status
glyphs are one sprite in the page rather than an inline copy per tag."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from typing import Any

from markupsafe import Markup

from hillab.records.writer import ResultsTree

# Urgency order (DESIGN.md's status key): what sorts first and how counts are listed
RANK = {
    "failed": 0,
    "broken": 1,
    "error": 2,
    "incomplete": 3,
    "unknown": 4,
    "running": 5,
    "queued": 6,
    "passed": 7,
    "skipped": 8,
}
# Always shown in a group's counts, quiet at zero; any other status only when it's there
ALWAYS = ("failed", "broken", "passed", "skipped")
# A history cell's class: one letter, since a page of a thousand strips holds 20,000 of them
CELL = {
    "passed": "p",
    "failed": "f",
    "broken": "b",
    "skipped": "s",
    "error": "e",
    "incomplete": "i",
    "unknown": "u",
    "queued": "q",
    "running": "r",
}
SEVERITY = ("blocker", "critical", "major", "high", "normal", "medium", "minor", "low", "trivial")
NO_TARGET = "no target"


def rank(status: str | None) -> int:
    return RANK.get(status or "", len(RANK))


def counts(statuses: Iterable[str | None]) -> list[tuple[str, int]]:
    """``(status, n)`` in urgency order: the four everyone looks for, even at 0, then any
    other status that's there."""
    n = Counter(s or "unknown" for s in statuses)
    keys = set(ALWAYS) | {s for s, k in n.items() if k}
    return [(s, n[s]) for s in sorted(keys, key=lambda s: (rank(s), s))]


def severity_key(value: str) -> tuple[int, str]:
    v = value.lower()
    return (SEVERITY.index(v) if v in SEVERITY else len(SEVERITY), v)


def pct(rate: float | None) -> str:
    """A pass rate, never rounded up to 100% nor down to 0%."""
    if rate is None:
        return "\u2013"  # an en dash, as the test pages show no figure
    if 0 < rate < 0.01:
        return "<1%"
    return f"{math.floor(rate * 100)}%"


class TestsPage:
    """The Tests page's rows, gathered one series at a time as ``build_tests`` writes each
    test's page, then laid out as the tree by ``context``."""

    __test__ = False  # pytest: not a test

    def __init__(self, tree: ResultsTree):
        self.tree = tree
        self._imported: dict[str, bool] = {}
        self.rows: list[dict[str, Any]] = []

    def imported(self, run_id: str) -> bool:
        """The run came from ``hil import junit`` (trigger ``import``)."""
        if run_id not in self._imported:
            try:
                trigger = self.tree.read_run(run_id).trigger
            except (OSError, ValueError):
                trigger = None
            self._imported[run_id] = trigger == "import"
        return self._imported[run_id]

    def add(
        self,
        ident: str,
        series: dict[str, Any],
        page: str,
        labels: dict[str, str],
    ) -> None:
        """One series: its history rows (newest first), the page written for it, and the
        labels of its newest attempt (``owner``, ``severity``)."""
        newest = series["rows"]
        last = newest[0]
        native = [r for r in newest if not r["emulated"]]
        history = [r["status"] for r in reversed(newest)]
        tally = Counter(history)
        self.rows.append(
            {
                "project": series["project"],
                "plan": series["plan"] or last.get("plan"),
                "test": ident,
                "variant": series["variant"],
                "target": series["target"],
                "page": page,
                "latest": last["status"],
                "cells": strip_cells([CELL.get(s, "u") for s in history]),
                "history_label": "history, oldest to newest: "
                + ", ".join(f"{tally[s]} {s}" for s in sorted(tally, key=rank)),
                "pass_rate": pct(series["summary"].get("pass_rate")),
                "flaky": any(r["flaky"] for r in native),
                "muted": last.get("muted"),
                "imported": self.imported(last["run_id"]),
                "owner": labels.get("owner"),
                "severity": labels.get("severity"),
            }
        )

    def context(self, glyphs: dict[str, str]) -> dict[str, Any]:
        """What tests.html.j2 renders: the tree, the page's totals, the filters' values, and
        the status glyphs (``glyphs``: the design's sprite, by name) as one sprite."""
        rows = sorted(self.rows, key=row_order)
        by_project: dict[str | None, dict[str | None, dict[str, list[dict[str, Any]]]]] = {}
        for r in rows:
            plans = by_project.setdefault(r["project"], {})
            plans.setdefault(r["plan"], {}).setdefault(r["test"], []).append(r)
        projects = []
        for project in sorted(by_project, key=lambda p: (p is None, p or "")):
            plans = []
            for plan in sorted(by_project[project], key=lambda p: (p is None, p or "")):
                tests = [
                    {"name": t, "rows": rs, "counts": counts(r["latest"] for r in rs)}
                    for t, rs in by_project[project][plan].items()
                ]
                tests.sort(key=lambda t: (rank(t["rows"][0]["latest"]), t["name"]))
                plans.append(
                    {
                        "name": plan,
                        "tests": tests,
                        "counts": counts(r["latest"] for t in tests for r in t["rows"]),
                    }
                )
            projects.append(
                {
                    "name": project,
                    "plans": plans,
                    "counts": counts(
                        r["latest"] for p in plans for t in p["tests"] for r in t["rows"]
                    ),
                }
            )
        chips = Counter(r["latest"] for r in rows)
        return {
            "projects": projects,
            "total": counts(r["latest"] for r in rows),
            "n_series": len(rows),
            "n_tests": len({(r["project"], r["plan"], r["test"]) for r in rows}),
            "chips": [
                *((s, chips[s]) for s in ("failed", "broken", "passed", "skipped")),
                ("flaky", sum(1 for r in rows if r["flaky"])),
                ("muted", sum(1 for r in rows if r["muted"])),
            ],
            "owners": sorted({r["owner"] for r in rows if r["owner"]}, key=str.lower),
            "severities": sorted({r["severity"] for r in rows if r["severity"]}, key=severity_key),
            "no_target": NO_TARGET,
            "sprite": sprite(glyphs),
        }


def row_order(r: dict[str, Any]) -> tuple[Any, ...]:
    return (rank(r["latest"]), r["variant"] or "", r["target"] or "")


def strip_cells(cells: list[str]) -> Markup:
    """A history strip's cells, as compact as HTML allows."""
    return Markup("".join(f"<i class={c}></i>" for c in cells))


def sprite(glyphs: dict[str, str]) -> Markup:
    """The status glyphs as symbols, once in the page, for ``<use href="#g-...">``."""
    body = "".join(
        f'<symbol id="g-{name}" viewBox="0 0 16 16">{inner}</symbol>'
        for name, inner in sorted(glyphs.items())
    )
    return Markup(f'<svg class="defs" aria-hidden="true">{body}</svg>')
