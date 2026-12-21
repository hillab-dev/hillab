"""The report's overview (index.html) and the runs list (runs.html): built from synthetic runs
written as a lab writes them (tests/helpers/report_lab.py), on an empty home, one run, many
runs, and one project's report. Every link in the folder resolves."""

from __future__ import annotations

import re
from datetime import timedelta

from hillab.home import Config, Home, NotifyConfig, ReportConfig
from hillab.records.index import Index
from hillab.records.models import RunRecord, TestRecord
from hillab.report.generate import generate
from tests.helpers.report_lab import AGENT, AGENT_STATIONS, CONFIG, STATIONS, fill
from tests.integration.test_report_portable import broken_links


def build(home, tmp_path, runs: int, jobs: int = 8, config: Config = CONFIG, **kw):
    index = Index(home.index_location)
    ids = fill(home, index, runs=runs, jobs=jobs) if runs else []
    site = tmp_path / "site"
    generate(home, index, config, site, **kw)
    return site, ids


def h2s(page: str) -> list[str]:
    return re.findall(r"<h2>([^<]+)</h2>", page)


def test_an_empty_home(home, tmp_path):
    site, _ = build(home, tmp_path, 0)
    page = (site / "index.html").read_text()
    assert "No runs yet." in page and "<h1>Overview</h1>" in page
    assert "No runs yet." in (site / "runs.html").read_text()
    assert broken_links(site) == []


def test_one_run(home, tmp_path):
    site, (only,) = build(home, tmp_path, 1)
    page = (site / "index.html").read_text()
    assert "The last 1 run," in page
    assert f'href="runs/{only}.html"' in page
    assert "Newest run" in page and "Status by run" in page
    # one run: no trend lines to draw, nothing newly failing
    assert "Run time, start to finish" not in page
    assert "No test failed in its newest run after passing in the one before." in page
    assert broken_links(site) == []


def test_many_runs(home, tmp_path):
    config = CONFIG.model_copy(update={"report": ReportConfig(history=20)})
    site, ids = build(home, tmp_path, 40, config=config)
    page = (site / "index.html").read_text()
    assert h2s(page) == [
        "Latest by branch",
        "Status",
        "Failures by cause",
        "Needs a look",
        "Time",
        "Retries and flaky jobs",
        "Failed and broken jobs by label",
    ]
    assert "The last 20 runs" in page
    # the newest run is linked, and nothing older than the window is in the trends
    assert f'href="runs/{ids[-1]}.html"' in page
    # the watched branch apart from the other refs, with a switch between them
    assert 'id="trend-watched"' in page and 'id="trend-other"' in page
    assert 'role="tablist"' in page and "Watched: main, master" in page
    # newly failing: t07 failed in the last runs after passing
    newly = page.split("<h3>Newly failing</h3>")[1].split("</table>")[0]
    assert "t07:hw" in newly
    flaky = page.split("<h3>Most flaky</h3>")[1].split("</table>")[0]
    assert re.search(r"t0[012]:hw", flaky)
    stations = page.split("<h3>Stations</h3>")[1].split("</table>")[0]
    assert STATIONS[0] in stations and "quarantined once" in stations
    assert STATIONS[1] in stations and STATIONS[2] not in stations
    # beelink's two outages: one row under Agents, none of its stations under Stations
    assert not [sid for sid in AGENT_STATIONS if sid in stations]
    agents = page.split("<h3>Agents</h3>")[1].split("</table>")[0]
    assert f'<span class="mono">{AGENT}</span>' in agents
    assert "<td>twice</td>" in agents and f'<td class="num">{len(AGENT_STATIONS)}</td>' in agents
    # failures by cause: codes ranked, a small multiple each, the numbers in a table
    causes = page.split("<h2>Failures by cause</h2>")[1].split("<h2>")[0]
    assert '<svg class="mini"' in causes and "Numbers per run" in causes
    totals = [int(n) for n in re.findall(r'</span></td><td class="num">(\d+)</td>', causes)]
    assert totals == sorted(totals, reverse=True) and totals
    # every status mark comes with its glyph and word in a legend
    assert page.count('class="viz-legend"') >= 3
    assert '<span class="word st-failed"><svg class="g"' in page
    # emulated jobs are left out of the timing, and the page says so
    assert "ran under emulation" in page
    # severity and owner, from the records' labels
    assert "<h3>By severity</h3>" in page and "<h3>By owner</h3>" in page
    assert ">critical<" in page and ">radio<" in page
    # every chart's numbers are in a table on the page
    assert page.count("<details") >= 5
    assert broken_links(site) == []


def test_the_runs_list_and_filters(home, tmp_path):
    site, ids = build(home, tmp_path, 6)
    runs = (site / "runs.html").read_text()
    assert all(f'href="runs/{i}.html"' in runs for i in ids)
    assert '<form class="filters" id="run-filters" hidden' in runs  # shown by its script
    assert 'data-ref="main"' in runs and 'data-event="pull_request"' in runs
    run_page = (site / "runs" / f"{ids[0]}.html").read_text()
    assert '<a href="../runs.html" aria-current="page">Runs</a>' in run_page
    assert (
        '<a href="index.html" aria-current="page">Overview</a>' in (site / "index.html").read_text()
    )


def test_the_run_page_charts(home, tmp_path):
    site, ids = build(home, tmp_path, 3)
    page = (site / "runs" / f"{ids[-1]}.html").read_text()
    assert '<svg class="seg"' in page and "<h2>Job durations</h2>" in page
    assert "Slowest" in page
    # a status at 0 keeps its word but takes no tape
    zero = re.findall(r'<b class="zero">0</b><span class="tag t-zero">', page)
    filled = re.findall(r'<b>(\d+)</b><span class="tag t-(\w+)">', page)
    assert all(int(n) > 0 for n, _ in filled)
    assert len(zero) + len(filled) == 4


def test_watched_branches_come_from_the_chat_rooms(home, tmp_path):
    config = CONFIG.model_copy(
        update={"notify": [NotifyConfig(url="https://chat.example/hook", branches=["pr-3"])]}
    )
    site, _ = build(home, tmp_path, 10, config=config)
    page = (site / "index.html").read_text()
    assert "Watched: pr-3" in page and "Watched: main" not in page


def test_one_projects_overview(home, tmp_path):
    site, ids = build(home, tmp_path, 12, project="fw")
    page = (site / "index.html").read_text()
    assert "<h3>Stations</h3>" not in page and "stations/" not in page
    assert "<h3>Agents</h3>" not in page
    latest = page.split("<h2>Latest by branch</h2>")[1].split("</table>")[0]
    assert "<td>fw</td>" in latest and "<td>app</td>" not in latest
    # app's runs (every fourth) are in neither page
    app = [i for n, i in enumerate(ids) if n % 4 == 3]
    text = page + (site / "runs.html").read_text()
    assert not [i for i in app if i in text]
    assert broken_links(site) == []


def test_the_runs_list_names_project_and_plan_as_the_overview_does(home, tmp_path):
    site, ids = build(home, tmp_path, 4)
    runs = (site / "runs.html").read_text()
    row = runs.split(f'href="runs/{ids[3]}.html"')[0].rsplit("<tr", 1)[1]
    assert 'data-project="app"' in row  # the repo's project; the run's own field is its plan
    assert "<th>Plan</th>" in runs
    assert re.search(r'<time datetime="[^"]+" title="[^"]+">\w{3} \d\d \d\d:\d\d</time>', runs)


def _one_job_run(home, index, at) -> None:
    """A small imported run: one job, one timed attempt."""
    from tests.helpers.records import Records, iso, summary
    from tests.helpers.report_lab import FW

    rec = TestRecord(
        test_id="ci/unit",
        job_id="j_imp",
        attempt=1,
        run_id="r_99999",
        variant="ci",
        target="host",
        status="passed",
        started_at=iso(at),
        duration_ms=4200,
    )
    out = Records(home, index)
    out.record(rec)
    job = summary(rec, test_id="unit", key="test:unit:ci", variant_kind="imported")
    out.run(
        RunRecord(
            run_id="r_99999",
            project="fw",
            repo=FW,
            commit="f" * 40,
            ref="main",
            event="push",
            trigger="import",
            outcome="passed",
            started_at=iso(at),
            jobs=[job],
        )
    )


def test_the_duration_histogram_skips_a_run_with_one_job(home, tmp_path):
    """A small imported run on top: the histogram is the newest run with several jobs', named;
    with no such run, there's none. Line charts give each point a focusable mark."""
    from tests.helpers.report_lab import START

    index = Index(home.index_location)
    ids = fill(home, index, runs=4, jobs=8)
    _one_job_run(home, index, START + timedelta(days=1))
    generate(home, index, CONFIG, tmp_path / "site")
    page = (tmp_path / "site" / "index.html").read_text()
    assert f"<h3>Job durations in run {ids[-1][-8:]}</h3>" in page
    assert "The newest run has one timed job" in page
    assert 'class="mark" tabindex="0"' in page.split("<h3>Run time")[1]

    other = Home.resolve(tmp_path / "home2").ensure()
    lone = Index(other.index_location)
    _one_job_run(other, lone, START)
    generate(other, lone, CONFIG, tmp_path / "lone")
    assert "Job durations" not in (tmp_path / "lone" / "index.html").read_text()
