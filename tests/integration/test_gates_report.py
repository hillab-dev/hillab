from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hillab import plugins
from hillab.home import Config, HealthConfig
from hillab.plan.compile import Filters
from hillab.records.index import Index
from hillab.sched.engine import Engine, RunRequest
from hillab.station.drivers.fake import FakeBoard

GATES = """\
gates:
  - id: rom-growth
    measurement: build.rom_bytes
    targets: [nrf52840dk/nrf52840]
    rule: "delta_pct <= 1.0"
  - id: must-pass
    tests: [unit, smoke]
    rule: passed
events:
  push:
    branches: [main]
"""


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(project: Path, msg: str) -> None:
    (project / "change.txt").write_text(msg)
    git(project, "add", "-A")
    git(project, "commit", "-qm", msg)


def setup(project: Path) -> None:
    plan = project / "hillab.yaml"
    plan.write_text(plan.read_text() + GATES)
    git(project, "init", "-q", "-b", "main")
    commit(project, "one")


def run(project, home, fake_lab, **kw):
    cfg = Config(health=HealthConfig(canary_idle=None))
    cfg.adapters.git_notes = True
    engine = Engine(home, cfg, inventory=fake_lab, index=Index(home.index_location))
    return engine.execute(engine.prepare(RunRequest(plan_root=project, event="push", **kw)))


def test_rom_growth_gate_and_report(project, home, fake_lab, monkeypatch):
    setup(project)
    first = run(project, home, fake_lab)
    assert first.outcome == "passed", [(g.id, g.result, g.details) for g in first.gates]
    rom = next(g for g in first.gates if g.id == "rom-growth")
    assert rom.result == "passed" and "nrf52840dk/nrf52840: no_baseline" in rom.notes

    commit(project, "two")
    monkeypatch.setenv("FAKE_ROM_EXTRA", "400")  # +2%
    second = run(project, home, fake_lab)
    assert second.baseline_run == first.run_id
    rom = next(g for g in second.gates if g.id == "rom-growth")
    assert rom.result == "failed" and "delta_pct=+2.01%" in rom.details[0], rom.details
    assert second.outcome == "failed"

    # git notes travel with the commit (the gitnotes plug-in's; without it, none is written)
    if plugins.get("gitnotes") is not None:
        note = git(project, "notes", "--ref=hillab", "show", "HEAD")
        assert "hillab failed" in note and "gate rom-growth: failed" in note
    else:
        with pytest.raises(subprocess.CalledProcessError):
            git(project, "notes", "--ref=hillab", "show", "HEAD")

    # the report shows why
    report = home.report_dir
    run_page = (report / "runs" / f"{second.run_id}.html").read_text()
    assert "rom-growth" in run_page and "delta_pct=+2.01%" in run_page and "(+2.01%)" in run_page
    assert (report / "trends.html").read_text().count("<svg") == 4
    assert "<polyline" in (report / "trends.html").read_text()
    tests_page = (report / "tests.html").read_text()
    assert 'data-name="smoke"' in tests_page  # the test's group, then its row per target
    assert 'hw <span class="tt-at">@ nrf52840dk/nrf52840</span>' in tests_page
    test_pages = list((report / "tests").glob("smoke__hw__*.html"))
    assert test_pages and "boot_to_ready" in test_pages[0].read_text()
    assert (report / "stations.html").exists()


def test_broken_is_unknown_not_failed(project, home, fake_lab):
    setup(project)
    for b in ("nrf-a", "nrf-b"):
        FakeBoard(b).update(plugged=False)
    record = run(project, home, fake_lab)
    must = next(g for g in record.gates if g.id == "must-pass")
    assert must.result == "unknown"
    assert record.outcome == "incomplete"


def test_new_vs_persistent_failure(project, home, fake_lab, monkeypatch):
    setup(project)
    run(project, home, fake_lab, filters=Filters(tests=["unit"]))
    commit(project, "two")
    monkeypatch.setenv("FAKE_UNIT_FAIL", "1")
    second = run(project, home, fake_lab, filters=Filters(tests=["unit"]))
    assert next(j for j in second.jobs if j.key.startswith("test:unit")).novelty == "new"
    commit(project, "three")
    third = run(project, home, fake_lab, filters=Filters(tests=["unit"]))
    assert next(j for j in third.jobs if j.key.startswith("test:unit")).novelty == "persistent"


def test_report_cli_rebuilds_index(project, home, fake_lab, tmp_path):
    from typer.testing import CliRunner

    from hillab.cli import app

    setup(project)
    run(project, home, fake_lab, filters=Filters(tests=["unit"]))
    out = tmp_path / "site"
    r = CliRunner().invoke(
        app, ["report", "--rebuild-index", "--out", str(out), "--home", str(home.root)]
    )
    assert r.exit_code == 0, r.output
    assert (out / "index.html").read_text().count("runs/r_") == 1


def test_report_cli_exports_a_run_as_junit(project, home, fake_lab, tmp_path):
    """A real run's records through the JUnit exporter: a suite per test job."""
    import xml.etree.ElementTree as ET

    from typer.testing import CliRunner

    from hillab.cli import app

    setup(project)
    rec = run(project, home, fake_lab)
    out = tmp_path / "junit"
    r = CliRunner().invoke(
        app, ["report", "--format", "junit", "--out", str(out), "--home", str(home.root)]
    )
    assert r.exit_code == 0, r.output
    root = ET.parse(out / f"junit-{rec.run_id}.xml").getroot()
    tests = [j for j in rec.jobs if j.kind == "test"]
    assert root.tag == "testsuites" and len(root) == len(tests)
    assert {s.get("id") for s in root} == {j.job_id for j in tests}
    assert int(root.get("tests", "0")) >= len(tests)


def test_the_report_shows_stored_flakiness_mutes_and_every_attempt(
    project, home, fake_lab, tmp_path, monkeypatch
):
    """Decision 0024: the report reads the stored verdict (no computation of its own), marks
    a muted failure, and renders the earlier attempts of a retried job."""
    from datetime import UTC, datetime, timedelta

    from hillab.report.generate import generate

    setup(project)
    plan = project / "hillab.yaml"
    until = (datetime.now(UTC).date() + timedelta(days=7)).isoformat()
    plan.write_text(
        plan.read_text().replace('args: ["', 'retries: 1\n    args: ["', 1)
        + f"known_issues:\n  - {{ test: unit, issue: 'acme#7', owner: bo, expires: '{until}' }}\n"
    )
    git(project, "add", "-A")
    git(project, "commit", "-qm", "retries and a mute")
    only = Filters(tests=["unit"])
    passed = run(project, home, fake_lab, filters=only)
    monkeypatch.setenv("FAKE_UNIT_FAIL", "1")
    failed = run(project, home, fake_lab, filters=only)  # same commit: flaky, and muted
    u = next(j for j in failed.jobs if j.key.startswith("test:unit"))
    assert u.status == "failed" and u.muted == "acme#7" and u.attempts == 2
    assert u.flaky and u.flaky_evidence[0] == passed.run_id
    out = generate(home, Index(home.index_location), Config(), tmp_path / "site")
    site = out.parent
    page = next((site / "tests").glob("unit*.html")).read_text()
    assert "muted: acme#7" in page
    assert "flaky in 1 of the last 2 decided runs" in page
    assert "Earlier attempts" in page
    assert passed.run_id[-8:] in page  # the evidence links the other run
    run_page = (site / "runs" / f"{failed.run_id}.html").read_text()
    assert "muted: acme#7" in run_page and "muted: test:unit" in run_page


SWEEP_TEST = """\
from hillab import Measurement, measures, phase, test


@phase
@measures(Measurement("rssi").with_unit("dBm").with_dimensions("channel").in_range(-90, None))
def sweep(t):
    for ch, v in ((11, -61), (26, -95)):
        t.measure("rssi", v, channel=ch)


test = test("sweep", [sweep])
"""


def test_the_report_tables_a_dimensioned_measurement(project, home, fake_lab, tmp_path):
    """Decision 0025: one row per point, each with its verdict."""
    from hillab.report.generate import generate

    setup(project)
    (project / "tests" / "sweep.py").write_text(SWEEP_TEST)
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "tests:\n",
            "tests:\n  - id: sweep\n    build: app\n    entry: tests/sweep.py:test\n"
            "    variants:\n      emu: { provider: qemu }\n",
            1,
        )
    )
    git(project, "add", "-A")
    git(project, "commit", "-qm", "sweep")
    record = run(project, home, fake_lab, filters=Filters(tests=["sweep"]))
    j = next(j for j in record.jobs if j.key.startswith("test:sweep"))
    assert j.status == "failed"
    out = generate(home, Index(home.index_location), Config(), tmp_path / "site")
    page = next((out.parent / "tests").glob("sweep*.html")).read_text()
    assert "2 points, -95dBm..-61dBm" in page
    assert '<table class="points"><tr><th>channel</th><th class="num">rssi</th>' in page
    assert '<td class="mono">26</td><td class="num">-95dBm</td>' in page


def test_a_forgotten_stations_page_leaves_the_report(home, tmp_path):
    """A station the report no longer lists (forgotten) leaves no page behind."""
    from types import SimpleNamespace

    from hillab.report.generate import generate
    from hillab.sched.state import SchedState

    home.ensure()
    index = Index(home.index_location)
    state = SchedState(index)
    info = SimpleNamespace(
        state="ready",
        health=0.0,
        jobs_seen=1,
        last_used=None,
        last_canary=None,
        canary_failures=0,
        owner=None,
    )
    state.save_station("bench/kept", info)
    state.save_station("bench/gone", info)
    out = generate(home, index, Config(), tmp_path / "site").parent
    assert (out / "stations" / "bench_gone.html").exists()
    state.forget_station("bench/gone")
    out = generate(home, index, Config(), tmp_path / "site").parent
    assert not (out / "stations" / "bench_gone.html").exists()
    assert (out / "stations" / "bench_kept.html").exists()
    assert "bench/gone" not in (out / "stations.html").read_text()


def test_the_report_is_floor_tape_and_opens_from_disk(project, home, fake_lab):
    """Every page links one stylesheet in the report's own folder: the design tokens with
    their fonts embedded, so a copied report or a CI artifact opens with nothing fetched."""
    from hillab.report.generate import generate

    setup(project)
    run(project, home, fake_lab)
    out = generate(home, Index(home.index_location), Config(), home.root / "site").parent
    css = (out / "assets" / "report.css").read_text()
    assert css.count("data:font/woff2;base64,") == 6 and 'url("fonts/' not in css
    assert "--tape-broken" in css and "http" not in css.split("*/", 1)[1]
    assert (out / "assets" / "hillab-wordmark.svg").is_file()
    for page in [out / "index.html", *(out / "runs").glob("*.html")]:
        html = page.read_text()
        assert "<style" not in html and "assets/report.css" in html
        assert "✓" not in html and "⚠" not in html  # glyphs come from the design's sprite
    run_page = next((out / "runs").glob("*.html")).read_text()
    assert '<span class="tag t-passed"><svg class="g"' in run_page
    from hillab import __version__

    assert f"by hillab {__version__}</span>" in run_page  # the build, for bug reports
