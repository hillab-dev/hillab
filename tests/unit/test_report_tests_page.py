"""The report's Tests page (report/tests_page.py, tests.html.j2): the tree of project, plan,
test and series, counts by status at each level, failing and broken first, the data the
filters read, imported runs marked, a page that holds a thousand series, and links that
stay inside the report."""

from __future__ import annotations

import re
import time
from html.parser import HTMLParser
from typing import Any

import pytest

from hillab.home import Home
from hillab.records.index import Index
from hillab.report.generate import ReportBuilder, _glyphs, generate
from hillab.report.tests_page import TestsPage, counts, pct
from tests.helpers.report_home import Shape, config_for, fill, repo
from tests.integration.test_report_portable import broken_links, local_links

BUDGET = 1_500_000  # bytes, for a page of 1,000 series


class Page(HTMLParser):
    """The page's rows (with their data attributes) and groups, in document order."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[dict[str, str | None]] = []
        self.groups: list[tuple[str, str]] = []  # (level, name)
        self.details_open: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        cls = a.get("class") or ""
        if tag == "li" and "tt-r" in cls.split():
            self.rows.append(a)
        if tag == "details":
            self.groups.append((cls, a.get("data-name") or ""))
            self.details_open.append("open" in a)


def parse(html: str) -> Page:
    p = Page()
    p.feed(html)
    return p


def series(
    statuses: list[str],
    *,
    project: str | None = "fw",
    plan: str = "fw-smoke",
    variant: str = "hw",
    target: str | None = "esp32c3",
    flaky: bool = False,
    muted: str | None = None,
    run: str = "r1",
) -> dict[str, Any]:
    """A series as ``test_history`` gives it: ``statuses`` oldest first."""
    rows = [
        {
            "status": s,
            "emulated": False,
            "flaky": flaky and i == len(statuses) - 1,
            "muted": muted if i == len(statuses) - 1 else None,
            "run_id": f"{run}-{i}",
            "plan": plan,
        }
        for i, s in enumerate(statuses)
    ]
    decided = [s for s in statuses if s in ("passed", "failed")]
    return {
        "project": project,
        "plan": plan,
        "variant": variant,
        "target": target,
        "rows": list(reversed(rows)),
        "summary": {"pass_rate": decided.count("passed") / len(decided) if decided else None},
    }


@pytest.fixture
def builder(home: Home, tmp_path) -> ReportBuilder:
    config = config_for(Shape())
    return ReportBuilder(home, Index(home.index_location), config, tmp_path / "site")


# ------------------------------------------------------------------ grouping, order, counts
def test_counts_list_the_usual_four_even_at_zero_in_urgency_order():
    assert counts(["passed", "passed", "failed"]) == [
        ("failed", 1),
        ("broken", 0),
        ("passed", 2),
        ("skipped", 0),
    ]
    assert [s for s, _ in counts(["error", "incomplete"])] == [
        "failed",
        "broken",
        "error",
        "incomplete",
        "passed",
        "skipped",
    ]


def test_a_pass_rate_never_rounds_to_all_or_nothing():
    assert pct(None) == "\u2013"  # an en dash
    assert pct(1.0) == "100%"
    assert pct(0.996) == "99%"
    assert pct(0.004) == "<1%"
    assert pct(0.0) == "0%"


def test_the_tree_puts_failing_and_broken_first(builder):
    page = TestsPage(builder.tree)
    add = page.add
    add("boot", series(["passed", "passed"], target="nrf52840dk"), "tests/a.html", {})
    add("boot", series(["passed", "failed"], target="esp32c3"), "tests/b.html", {})
    add("boot", series(["failed", "broken"], target="rp2040"), "tests/c.html", {})
    add("uart", series(["passed"]), "tests/d.html", {})
    add("ble", series(["broken"], plan="fw-nightly"), "tests/e.html", {})
    add("ota", series(["passed"], project="gw", plan="gw-smoke"), "tests/f.html", {})
    add("local", series(["passed"], project=None, plan="bench"), "tests/g.html", {})
    ctx = page.context(_glyphs())
    assert [p["name"] for p in ctx["projects"]] == ["fw", "gw", None]  # local runs last
    fw = ctx["projects"][0]
    assert [p["name"] for p in fw["plans"]] == ["fw-nightly", "fw-smoke"]
    smoke = fw["plans"][1]
    assert [t["name"] for t in smoke["tests"]] == ["boot", "uart"]
    boot = smoke["tests"][0]
    assert [r["target"] for r in boot["rows"]] == ["esp32c3", "rp2040", "nrf52840dk"]
    assert dict(boot["counts"]) == {"failed": 1, "broken": 1, "passed": 1, "skipped": 0}
    assert dict(fw["counts"]) == {"failed": 1, "broken": 2, "passed": 2, "skipped": 0}
    assert ctx["n_series"] == 7 and ctx["n_tests"] == 5
    assert dict(ctx["total"])["broken"] == 2


def test_rows_carry_what_the_filters_read(builder):
    page = TestsPage(builder.tree)
    page.add(
        "boot",
        series(["failed", "passed"], flaky=True),
        "tests/a.html",
        {"owner": "ana", "severity": "critical"},
    )
    page.add("uart", series(["failed"], muted="known issue #12", target=None), "tests/b.html", {})
    page.add("ble", series(["passed"]), "tests/c.html", {"severity": "minor"})
    builder.write("tests.html", "tests.html.j2", title="Tests", **page.context(_glyphs()))
    html = (builder.out / "tests.html").read_text()
    rows = {f"{r['data-s']}{r.get('data-t') or ''}": r for r in parse(html).rows}
    boot = rows["passedesp32c3"]
    assert boot["data-o"] == "ana" and boot["data-v"] == "critical"
    assert "data-f" in boot and "data-m" not in boot and "data-i" not in boot
    uart = rows["failedno target"]
    assert "data-m" in uart and "data-f" not in uart and "data-o" not in uart
    # the filters' choices: owners and severities in the page, severities by weight
    assert '<option value="">Any owner</option><option>ana</option>' in html
    assert re.search(r"<option>critical</option><option>minor</option>", html)
    # the bar is hidden until the script shows it; the tree is open without it
    assert re.search(r'<form class="tt-bar"[^>]*hidden>', html)
    assert all(parse(html).details_open)
    # glyphs are one sprite, referenced: not an inline copy per tag
    assert html.count('<symbol id="g-failed"') == 1
    assert 'href="#g-failed"' in html


def test_no_tests_yet(builder):
    page = TestsPage(builder.tree)
    builder.write("tests.html", "tests.html.j2", title="Tests", **page.context(_glyphs()))
    html = (builder.out / "tests.html").read_text()
    assert "No test has run yet" in html and "tt-bar" not in html


# ------------------------------------------------------------------ a generated report
@pytest.fixture
def written(home):
    shape = Shape(
        overrides={
            ("firmware", "firmware-smoke", "boot_000", "hw", "esp32c3"): "failing",
            ("firmware", "firmware-smoke", "uart_001", "qemu", "nrf52840dk"): "broken",
        }
    )
    return shape, fill(home, shape)


def test_the_report_lists_every_series_in_its_tree(home, tmp_path, written):
    shape, truth = written
    site = tmp_path / "site"
    generate(home, Index(home.index_location), config_for(shape), site)
    html = (site / "tests.html").read_text()
    page = parse(html)
    assert len(page.rows) == len(truth)
    # each row: its status, its target, and its labels as the records have them
    seen: dict[tuple[Any, ...], int] = {}
    for r in page.rows:
        k = (r["data-s"], r["data-t"], r.get("data-o"), r.get("data-v"))
        seen[k] = seen.get(k, 0) + 1
    want: dict[tuple[Any, ...], int] = {}
    for (_, _, _, _, target), t in truth.items():
        k = (t["latest"], target, t["owner"], t["severity"])
        want[k] = want.get(k, 0) + 1
    assert seen == want
    assert sum(1 for r in page.rows if "data-i" in r) == sum(
        1 for t in truth.values() if t["imported"]
    )
    assert sum(1 for r in page.rows if "data-m" in r) == sum(
        1 for t in truth.values() if t["muted"] and t["latest"] == "failed"
    )
    # imported runs: a neutral chip, never a status tape
    assert re.search(r'<span class="chip"[^>]*>imported</span>', html)
    # projects in order, plans under them; within a plan the failing test comes first
    projects = [n for c, n in page.groups if c == "tt-p"]
    assert projects == sorted(projects)
    smoke = html.index('data-name="firmware-smoke"')
    first_test = re.compile(r'<details class="tt-t" open data-name="([^"]+)"').search(html, smoke)
    assert first_test
    assert {
        t["latest"] for k, t in truth.items() if k[1] == "firmware-smoke" and k[2] == first_test[1]
    } & {"failed", "broken"}
    # the totals agree with the rows
    total = re.search(r'id="tt-total">(.*?)</p>', html, re.S)
    assert total
    failed = sum(1 for t in truth.values() if t["latest"] == "failed")
    assert f"<b>{failed}</b> failed" in total[1]
    # every link on the page reaches a file in the report (the run pages link stations this
    # synthetic lab doesn't have, so only this page is checked here)
    links = local_links(site / "tests.html")
    assert len([h for h in links if h.startswith("tests/")]) == len(truth)
    assert [h for h in links if not (site / h).resolve().is_file()] == []


def test_one_projects_report_lists_that_project_only(home, tmp_path, written):
    shape, truth = written
    site = tmp_path / "site"
    generate(home, Index(home.index_location), config_for(shape), site, project="sensor-hub")
    html = (site / "tests.html").read_text()
    page = parse(html)
    assert [n for c, n in page.groups if c == "tt-p"] == ["sensor-hub"]
    assert len(page.rows) == sum(1 for k in truth if k[0] == "sensor-hub")
    assert "firmware" not in html and repo("firmware") not in html
    assert broken_links(site) == []


# ------------------------------------------------------------------ size
def test_a_thousand_series_stay_under_the_budget(builder):
    """1,000 series with a full history (20 runs) each, long names, labels on most: the
    page stays under 1.5 MB and renders in well under a second."""
    page = TestsPage(builder.tree)
    statuses = ["passed"] * 17 + ["failed", "broken", "passed"]
    n = 0
    for p in range(5):
        for plan in range(4):
            for t in range(25):
                for target in ("nrf5340dk_nrf5340_cpuapp", "esp32c3_devkitm"):
                    n += 1
                    page.add(
                        f"bluetooth_peripheral_hr_{t:03d}",
                        series(
                            statuses if n % 7 else list(reversed(statuses)),
                            project=f"project-{p}",
                            plan=f"project-{p}-plan-{plan}",
                            variant="hardware",
                            target=target,
                            flaky=n % 11 == 0,
                            run=f"01JTESTRUN{n:016d}",
                        ),
                        f"tests/bluetooth_peripheral_hr_{t:03d}__hardware__{target}__project-{p}.html",
                        {"owner": "firmware-team", "severity": "critical"} if n % 3 else {},
                    )
    assert n == 1000
    started = time.perf_counter()
    builder.write("tests.html", "tests.html.j2", title="Tests", **page.context(_glyphs()))
    took = time.perf_counter() - started
    size = (builder.out / "tests.html").stat().st_size
    assert size < BUDGET, size
    assert took < 5, took  # a slow CI runner; about 0.05 s on a laptop
    assert len(parse((builder.out / "tests.html").read_text()).rows) == 1000
