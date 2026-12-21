"""The report's case pages (report/cases.py) and the evidence shown inline on test and case
pages (report/evidence.py): logs, images, text attachments, all from the scrubbed copies."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hillab.home import Home, ReportConfig
from hillab.records.index import Index
from hillab.records.models import PhaseRecord
from hillab.report import cases as case_pages
from hillab.report import evidence
from hillab.report.generate import generate
from tests.helpers.report_suite import CONFIG, PNG, Suite
from tests.integration.test_report_portable import broken_links

BOOT = "test_boot.py/test_banner"
BLE = "test_ble.py/test_connect"
TOKEN = "hlt_" + "a1B2c3D4e5F6g7H8i9J0k1L2"
HOSTILE = "</pre><script>alert('x')</script>"


@pytest.fixture
def suite(home: Home, index_location) -> Suite:
    return Suite(home, Index(index_location))


def build(suite: Suite, out: Path, **kw) -> Path:
    generate(suite.home, suite.idx, kw.pop("config", CONFIG), out, **kw)
    return out


def case_page(site: Path, path: str) -> Path:
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", path)
    [page] = site.glob(f"cases/*/{name}.html")
    return page


def test_a_case_page_has_its_history_messages_and_runs(suite, tmp_path):
    first = suite.run({BOOT: ("passed", 300, None), BLE: ("passed", 2000, None)})
    suite.run({BOOT: ("passed", 320, None), BLE: ("failed", 2100, "no CONNECT_IND in 2 s")})
    last = suite.run({BOOT: ("passed", 310, None), BLE: ("passed", 1900, None)})
    site = build(suite, tmp_path / "site")
    html = case_page(site, BLE).read_text()
    assert "test_connect" in html and "smoke" not in html
    assert 'href="../../tests/suite__hw__board__demo.html"' in html  # back to its test
    assert f'href="../../runs/{first}.html"' in html and f'href="../../runs/{last}.html"' in html
    assert "67%" in html and "(2/3 decided)" in html
    assert "no CONNECT_IND in 2 s" in html and "Last messages" in html
    assert "Duration of its passes" in html  # two passes: a chart
    assert 'aria-current="page">Tests' in html

    test = next((site / "tests").glob("suite*.html")).read_text()
    for path in (BOOT, BLE):  # each leaf links its page and has its own strip
        assert f'href="../{case_page(site, path).relative_to(site).as_posix()}"' in test
    assert test.count('class="strip cs"') == 2
    assert "oldest to newest: 2 passed, 1 failed" in test  # the strip's label


def test_a_case_page_shows_the_console_lines_from_while_it_ran(suite, tmp_path):
    suite.run({BOOT: ("passed", 300, None), BLE: ("failed", 2000, "timed out")})
    site = build(suite, tmp_path / "site")
    html = case_page(site, BLE).read_text()
    assert "from while the case ran" in html
    assert "&gt;&gt; test_connect starts" in html and "!! timed out" in html
    assert "test_banner" not in html.split("Console log", 1)[1]  # the other case's lines
    assert re.search(r'href="\.\./\.\./files/[^"]+/attachments/console-dut\.log"', html)


def test_a_twister_case_shows_the_log_tail_and_says_so(suite, tmp_path):
    suite.run(
        {"kernel.common/test_a": ("passed", 5, None), "kernel.common/test_b": ("failed", 7, "x")},
        shape="twister",
    )
    site = build(suite, tmp_path / "site")
    html = case_page(site, "kernel.common/test_b").read_text()
    assert "doesn't record when each case started" in html
    assert "test_a PASSED" in html and "Runner log" in html


def test_big_suites_get_pages_for_the_cases_worth_a_look(suite, tmp_path, monkeypatch):
    monkeypatch.setattr(case_pages, "ALL_PAGES", 3)
    steady = {f"t.py/test_{i}": ("passed", 5, None) for i in range(4)}
    suite.run({**steady, "t.py/flips": ("passed", 5, None), "t.py/fails": ("failed", 5, "no")})
    suite.run({**steady, "t.py/flips": ("skipped", 5, None), "t.py/fails": ("failed", 5, "no")})
    site = build(suite, tmp_path / "site")
    pages = sorted(p.name for p in site.glob("cases/*/*.html"))
    assert pages == ["t.py_fails.html", "t.py_flips.html"]
    test = next((site / "tests").glob("suite*.html")).read_text()
    assert "2 of these 6 cases have a page" in test
    assert test.count('class="strip cs"') == 6  # every case keeps its strip


def test_case_pages_no_longer_in_the_window_are_pruned(suite, tmp_path):
    suite.run({BOOT: ("passed", 5, None), BLE: ("passed", 5, None)})
    site = build(suite, tmp_path / "site")
    gone = case_page(site, BLE)
    stale = site / "cases" / "old-test" / "x.html"
    stale.parent.mkdir(parents=True)
    stale.write_text("from a test that's gone")
    suite.run({BOOT: ("passed", 5, None)})
    config = CONFIG.model_copy(update={"report": ReportConfig(history=1)})
    build(suite, site, config=config)
    assert not gone.exists() and case_page(site, BOOT).exists()
    assert not stale.parent.exists()


def test_a_project_report_has_its_case_pages_and_no_one_elses(suite, tmp_path):
    suite.run({BOOT: ("passed", 5, None)})
    site = build(suite, tmp_path / "site", project="demo")  # no station pages, no links to them
    assert case_page(site, BOOT).exists()
    assert broken_links(site) == []
    build(suite, site, project="other")
    assert not (site / "cases").exists()


def test_test_and_case_pages_link_only_inside_the_report(suite, tmp_path):
    suite.run(
        {BOOT: ("passed", 5, None), BLE: ("failed", 9, "x")},
        files={"shot.png": PNG, "notes.txt": b"hello\n", "dump.bin": b"\0\1\2"},
        case_files={BLE: ["shot.png", "notes.txt", "dump.bin"]},
    )
    site = build(suite, tmp_path / "site")
    assert list(site.glob("cases/*/*.html"))
    # the station pages come from the lab's state, which these records alone don't make
    bad = [b for b in broken_links(site) if not b.endswith("stations/lab_a.html")]
    assert bad == []


def test_hostile_log_lines_are_escaped(suite, tmp_path):
    suite.run(
        {BOOT: ("failed", 5, HOSTILE)},
        extra_log=[f"[2026-12-10T11:00:00.001Z] {HOSTILE} \x1b[31mred\x1b[0m\x07"],
    )
    site = build(suite, tmp_path / "site")
    for page in (next((site / "tests").glob("suite*.html")), case_page(site, BOOT)):
        html = page.read_text()
        assert "<script>alert" not in html, page
        assert "&lt;/pre&gt;&lt;script&gt;" in html
        assert "\x1b" not in html and "\x07" not in html


def test_images_are_shown_and_svg_only_as_an_img(suite, tmp_path):
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><polyline points="0,0 1,1"/><script>x()</script></svg>'
    suite.run(
        {BOOT: ("passed", 5, None)},
        files={"scope.png": PNG, "eye.svg": svg, "photo.JPEG": PNG},
        case_files={BOOT: ["scope.png", "eye.svg"]},
    )
    site = build(suite, tmp_path / "site")
    test = next((site / "tests").glob("suite*.html")).read_text()
    for name in ("scope.png", "eye.svg", "photo.JPEG"):
        m = re.search(rf'<img src="(\.\./files/[^"]+/attachments/{re.escape(name)})"', test)
        assert m, name
        assert (site / "tests" / m[1]).resolve().is_file()
    case = case_page(site, BOOT).read_text()
    assert '<img src="../../files/' in case and "eye.svg" in case
    for html in (test, case):
        assert "<polyline" not in html and "x()" not in html


def test_text_attachments_inline_are_short_scrubbed_and_from_the_copies(suite, tmp_path):
    suite.run(
        {BOOT: ("failed", 5, f"auth with {TOKEN} refused")},
        files={
            "config.json": f'{{"token": "{TOKEN}"}}'.encode(),
            "big.txt": b"x" * (evidence.TEXT_MAX + 1),
            "blob.bin": b"\0\1\2\3",
        },
        extra_log=[f"[2026-12-10T11:00:00.001Z] login {TOKEN}"],
        case_files={BOOT: ["config.json"]},
    )
    site = build(suite, tmp_path / "site")
    test = next((site / "tests").glob("suite*.html")).read_text()
    case = case_page(site, BOOT).read_text()
    for html in (test, case):
        assert TOKEN not in html
    assert "***hlt_token***" in test and "&#34;token&#34;" in test  # the JSON, inline
    assert '<details class="text-file"><summary><span class="mono">big.txt' not in test
    assert ">big.txt</a>" in test and ">blob.bin</a>" in test  # links only
    assert "***hlt_token***" in case  # the message, scrubbed as the files are


def test_a_log_tail_reads_the_end_and_says_whether_there_is_more(tmp_path):
    log = tmp_path / "console-dut.log"
    log.write_text("".join(f"[2026-12-10T10:00:{i % 60:02d}.000Z] line {i}\n" for i in range(500)))
    lines, more = evidence.tail(log)
    assert len(lines) == evidence.TAIL_LINES and more
    assert lines[0].endswith("line 300") and lines[-1].endswith("line 499")
    view = evidence.log_tail(log, "attachments/console-dut.log", "x/")
    assert (
        view and view["stamped"] and view["lines"][0] == {"t": "10:00:00.000", "text": "line 300"}
    )
    short = tmp_path / "short.log"
    short.write_text("a\nb\n")
    assert evidence.tail(short) == (["a", "b"], False)


def test_a_log_slice_is_the_stamped_lines_in_the_span(tmp_path):
    log = tmp_path / "console-dut.log"
    log.write_text(
        "boot banner\n"
        "[2026-12-10T10:00:01.000Z] one\n"
        "[2026-12-10T10:00:02.000Z] two\n"
        "continued\n"
        "[2026-12-10T10:00:03.500Z] three\n"
    )
    got = evidence.log_slice(
        log, "console-dut.log", "", "2026-12-10T10:00:02.000Z", "2026-12-10T10:00:03.000Z"
    )
    assert got and [ln["text"] for ln in got["lines"]] == ["two", "continued"]
    assert got["kind"] == "slice" and not got["more"]
    assert (
        evidence.log_slice(log, "l", "", "2026-12-11T00:00:00.000Z", "2026-12-11T01:00:00.000Z")
        is None
    )
    plain = tmp_path / "twister.log"
    plain.write_text("no stamps\n")
    assert evidence.log_slice(plain, "l", "", "0", "9") is None


def test_a_case_span_comes_from_its_phase_and_a_subtest_takes_its_tests():
    from hillab.records.models import TestRecord

    rec = TestRecord(
        test_id="demo/suite",
        job_id="j",
        run_id="r",
        status="passed",
        started_at="2026-12-10T10:00:00.000Z",
        phases=[
            PhaseRecord(
                name="t.py::test_a", started_at="2026-12-10T10:00:00.000Z", duration_ms=1500
            ),
            PhaseRecord(name="t.py::TestB::test_c", started_at="2026-12-10T10:00:02.000Z"),
        ],
    )
    assert evidence.case_span(rec, "t.py/test_a") == (
        "2026-12-10T10:00:00.000Z",
        "2026-12-10T10:00:01.500Z",
    )
    assert evidence.case_span(rec, "t.py/test_a/wifi")[0] == "2026-12-10T10:00:00.000Z"  # type: ignore[index]
    assert evidence.case_span(rec, "t.py/TestB::test_c") is not None
    assert evidence.case_span(rec, "t.py/test_ab") is None


def test_phases_nest_under_their_subtests():
    phases = [
        PhaseRecord(name="setup", kind="setup", duration_ms=5),
        PhaseRecord(name="scan", subtest="radio/wifi", duration_ms=10, result="fail"),
        PhaseRecord(name="join", subtest="radio/wifi", duration_ms=20),
        PhaseRecord(name="adv", subtest="radio/ble", duration_ms=7),
        PhaseRecord(name="teardown", kind="teardown", duration_ms=1),
    ]
    got = [
        (i.get("group") or i["phase"].name, i["depth"], i.get("ms"), i.get("bad"))
        for i in evidence.phase_tree(phases)
    ]
    assert got == [
        ("setup", 0, None, None),
        ("radio", 0, 37, "fail"),
        ("wifi", 1, 30, "fail"),
        ("scan", 2, None, None),
        ("join", 2, None, None),
        ("ble", 1, 7, None),
        ("adv", 2, None, None),
        ("teardown", 0, None, None),
    ]
