from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from hillab.plan.check import check_plan
from hillab.plan.compile import CompileError, Filters, compile_plan
from hillab.plan.loader import load_plan
from hillab.station.inventory import Inventory

GOLDEN = Path(__file__).parent.parent / "fixtures" / "golden"

BASE = """\
schema_version: "1"
name: demo
defaults:
  toolchain: "zephyr-sdk@0.17.4"
builds:
  - id: app
    source: app
    targets: [nrf52840dk/nrf52840, qemu_cortex_m3]
tests:
  - id: smoke
    build: app
    entry: tests/smoke.py:test
    variants:
      emu: { provider: qemu }
      hw: { provider: lab, requires: { board: nrf52840dk } }
"""


def write_plan(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "hillab.yaml"
    p.write_text(text)
    return p


def codes(lp) -> list[str]:
    return [d.code for d in lp.diagnostics if d.severity == "error"]


def test_spec_example_checks_clean(spec_example):
    lp = load_plan(spec_example)
    check_plan(lp, Inventory.load(spec_example / "lab"))
    assert lp.ok, [str(d) for d in lp.diagnostics]


@pytest.mark.parametrize("event", ["pr", "push", "nightly"])
def test_spec_example_job_graph_golden(spec_example, event):
    lp = load_plan(spec_example)
    graph = compile_plan(lp.plan, event, Inventory.load(spec_example / "lab"))
    actual = [
        {"key": j.key, "depends_on": j.depends_on, "needs": j.needs, "timeout_s": j.timeout_s}
        for j in graph.topo_order()
    ]
    golden = GOLDEN / f"spec_example_{event}.json"
    if not golden.exists():  # first run writes the golden file
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(json.dumps(actual, indent=2) + "\n")
    assert actual == json.loads(golden.read_text())


def test_pr_event_keeps_hardware_off(spec_example):
    lp = load_plan(spec_example)
    graph = compile_plan(lp.plan, "pr", Inventory.load(spec_example / "lab"))
    assert not [j for j in graph.jobs if j.variant_kind == "hardware"]


def test_lab_variant_without_inventory_is_unresolved(spec_example):
    lp = load_plan(spec_example)
    graph = compile_plan(lp.plan, "push", None)
    hw = [j for j in graph.jobs if j.variant_kind == "hardware"]
    assert hw and all(j.target is None for j in hw)


def test_filters(spec_example):
    lp = load_plan(spec_example)
    inv = Inventory.load(spec_example / "lab")
    g = compile_plan(lp.plan, "push", inv, Filters(kinds=["emulated"]))
    assert [j.key for j in g.jobs if j.kind == "test"] == ["test:smoke:emu:qemu_cortex_m3"]
    # a narrowed run builds only what its tests run on
    assert {j.target for j in g.jobs if j.kind == "build"} == {"qemu_cortex_m3"}
    g = compile_plan(lp.plan, "push", inv, Filters(targets=["qemu_cortex_m3"]))
    assert {j.target for j in g.jobs} == {"qemu_cortex_m3"}
    with pytest.raises(CompileError, match="needs"):
        compile_plan(lp.plan, "push", inv, Filters(tests=["ble-power"]))


def test_the_job_filter_keeps_one_job_and_its_build(spec_example):
    lp = load_plan(spec_example)
    inv = Inventory.load(spec_example / "lab")
    for job in compile_plan(lp.plan, "push", inv).jobs:
        if job.needs:
            continue
        g = compile_plan(lp.plan, "push", inv, Filters(job=job.key))
        assert {j.key for j in g.jobs} == {job.key, *job.depends_on}
    with pytest.raises(CompileError, match="no job test:smoke:hw:gone"):
        compile_plan(lp.plan, "push", inv, Filters(job="test:smoke:hw:gone"))


def test_qemu_variant_picks_qemu_targets(tmp_path):
    lp = load_plan(write_plan(tmp_path, BASE))
    g = compile_plan(lp.plan, "manual")
    assert "test:smoke:emu:qemu_cortex_m3" in [j.key for j in g.jobs]


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        (('schema_version: "1"', "schema_version: 1"), "schema"),
        (('toolchain: "zephyr-sdk@0.17.4"', "toolchain: 0.17"), "schema"),
        (("build: app", "build: nope"), "unknown_build"),
        (("emu: { provider: qemu }", "emu: { provider: qemu, bogus: 1 }"), "schema"),
        (("emu: { provider: qemu }", "emu: { provider: renode }"), "unknown_provider"),
        (("board: nrf52840dk }", 'board: nrf52840dk, rev: ">=x1" }'), "selector"),
    ],
)
def test_check_errors(tmp_path, patch, code):
    lp = load_plan(write_plan(tmp_path, BASE.replace(*patch)))
    check_plan(lp)
    assert code in codes(lp), [str(d) for d in lp.diagnostics]


def test_check_pytest_runner(tmp_path):
    pt = "    runner: pytest\n    entry: tests/hil\n"
    text = BASE.replace("    entry: tests/smoke.py:test\n", pt)
    lp = load_plan(write_plan(tmp_path, text))
    check_plan(lp)
    assert codes(lp) == ["entry_missing"]
    (tmp_path / "tests" / "hil").mkdir(parents=True)
    lp = load_plan(write_plan(tmp_path, text.replace("tests/hil", "tests/hil::test_x")))
    check_plan(lp)
    assert codes(lp) == []  # a directory, file or node id; no ":name" needed
    lp = load_plan(
        write_plan(
            tmp_path, BASE.replace("    entry: tests/smoke.py:test\n", "    runner: pytest\n")
        )
    )
    check_plan(lp)
    assert codes(lp) == ["schema"]


def test_check_reports_line_numbers(tmp_path):
    lp = load_plan(write_plan(tmp_path, BASE.replace("build: app", "build: nope")))
    check_plan(lp)
    d = next(d for d in lp.diagnostics if d.code == "unknown_build")
    assert d.line == 11


def test_check_ambiguous_scalar_and_anchor(tmp_path):
    text = BASE + "events:\n  push:\n    branches: &b [main]\n  tag:\n    tags: *b\n    cron: yes\n"
    lp = load_plan(write_plan(tmp_path, text))
    msgs = " ".join(d.message for d in lp.diagnostics)
    assert "anchors" in msgs and "ambiguous" in msgs


def test_check_needs_rules(tmp_path):
    text = (
        BASE
        + """\
  - id: power
    build: app
    entry: tests/p.py:test
    needs: [smoke]
    variants:
      hw: { provider: lab, requires: { board: nrf52840dk } }
events:
  push:
    run: [power]
"""
    )
    lp = load_plan(write_plan(tmp_path, text))
    check_plan(lp)
    assert "needs_not_selected" in codes(lp)


def test_check_needs_cycle(tmp_path):
    text = BASE.replace(
        "    variants:\n      emu", "    needs: [smoke]\n    variants:\n      emu", 1
    )
    lp = load_plan(write_plan(tmp_path, text))
    check_plan(lp)
    assert "needs_cycle" in codes(lp)


def test_check_scheduled_event_needs_cron(tmp_path):
    lp = load_plan(write_plan(tmp_path, BASE + "events:\n  nightly:\n    run: [smoke]\n"))
    check_plan(lp)
    assert "event_cron" in codes(lp)


def test_check_gates(tmp_path):
    text = (
        BASE
        + """\
gates:
  - id: size
    measurement: build.rom_bytes
    targets: [nrf52840dk/nrf52840, nope]
    rule: "delta_pct <= 1.0"
  - id: bad
    tests: [smoke]
    rule: "delta_pct <=="
events:
  pr:
    run: ["smoke:emu"]
  push:
    run: []
"""
    )
    lp = load_plan(write_plan(tmp_path, text))
    check_plan(lp)
    errs = codes(lp)
    assert "gate_targets" in errs and "gate_rule" in errs


def test_gate_scope_error(tmp_path):
    text = (
        BASE
        + """\
  - id: other
    build: app
    entry: tests/o.py:test
    variants:
      emu: { provider: qemu }
gates:
  - id: must-pass
    tests: [smoke, other]
    rule: passed
events:
  push:
    run: [smoke]
"""
    )
    lp = load_plan(write_plan(tmp_path, text))
    check_plan(lp)
    assert "gate_scope" in codes(lp)


def test_lab_variant_with_no_matching_device(tmp_path, spec_example):
    lp = load_plan(write_plan(tmp_path, BASE.replace("board: nrf52840dk }", "board: stm32 }")))
    check_plan(lp, Inventory.load(spec_example / "lab"))
    assert "lab_no_target" in codes(lp)


def test_a_variant_no_station_can_run_is_one_job_that_says_why(tmp_path, spec_example):
    inv = Inventory.load(spec_example / "lab")
    lp = load_plan(write_plan(tmp_path, BASE.replace("board: nrf52840dk }", "board: stm32 }")))
    g = compile_plan(lp.plan, "manual", inv, Filters(tests=["smoke"]))
    (gap,) = [j for j in g.jobs if j.no_station]
    assert gap.variant_kind == "hardware" and gap.depends_on == []  # no build is made for it
    assert "board=stm32" in gap.no_station or "stm32" in gap.no_station
    assert [j for j in g.jobs if j.kind == "test" and not j.no_station]  # the others stay
    # a target this run leaves out is no gap in the lab
    ok = load_plan(write_plan(tmp_path, BASE))
    g = compile_plan(ok.plan, "manual", inv, Filters(targets=["qemu_cortex_m3"]))
    assert not [j for j in g.jobs if j.no_station]


def test_include_local_fragment(tmp_path):
    (tmp_path / "shared.yaml").write_text(
        "tests:\n  - id: extra\n    build: app\n    entry: t.py:x\n    variants:\n      emu: { provider: qemu }\n"
    )
    lp = load_plan(write_plan(tmp_path, BASE + "include: [shared.yaml]\n"))
    assert lp.ok, [str(d) for d in lp.diagnostics]
    assert lp.plan.test_by_id("extra") is not None


def test_include_git_ref_rejected(tmp_path):
    lp = load_plan(write_plan(tmp_path, BASE + 'include: ["git+https://x/y.yaml@v1"]\n'))
    assert "unsupported" in codes(lp)


def test_check_limits_against_declared_measurements(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "smoke.py").write_text(
        "from hillab import Measurement, measures, phase, test, units\n"
        "@phase\n@measures(Measurement('pair_time').with_unit(units.SECOND))\ndef p(t):\n    t.measure('pair_time', 1)\n"
        "test = test('smoke', [p])\n"
    )
    text = BASE.replace(
        "    variants:\n      emu",
        "    limits:\n      pair_time: { max: 2uA }\n      nope: { max: 1s }\n    variants:\n      emu",
        1,
    )
    lp = load_plan(write_plan(tmp_path, text))
    check_plan(lp)
    errs = codes(lp)
    assert "limit_unit" in errs and "limit_undeclared" in errs


def test_init_scaffold_checks_clean(tmp_path):
    from typer.testing import CliRunner

    from hillab.cli import app

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "CMakeLists.txt").write_text("")
    (tmp_path / "app" / "prj.conf").write_text("")
    r = CliRunner().invoke(app, ["init", str(tmp_path)])
    assert r.exit_code == 0, r.output
    lp = load_plan(tmp_path)
    check_plan(lp)
    assert lp.ok, [str(d) for d in lp.diagnostics]


def test_init_emulated_needs_no_board(tmp_path):
    from typer.testing import CliRunner

    from hillab.cli import app

    (tmp_path / "CMakeLists.txt").write_text("find_package(Zephyr)\n")
    (tmp_path / "prj.conf").write_text("")
    r = CliRunner().invoke(app, ["init", str(tmp_path), "--emulated"])
    assert r.exit_code == 0, r.output
    assert "hillab run" in r.output and "lab/" not in r.output
    assert not (tmp_path / "lab").exists()
    lp = load_plan(tmp_path)
    check_plan(lp)
    assert [d.code for d in lp.diagnostics] == []  # no "no inventory" warning either
    assert sorted(j.key for j in compile_plan(lp.plan, "manual").jobs) == [
        "build:app:qemu_cortex_m3",
        "test:smoke:emu:qemu_cortex_m3",
    ]
    # the board comes later: the plan is kept, and the inventory is written
    r = CliRunner().invoke(app, ["init", str(tmp_path), "--no-detect"])
    assert r.exit_code == 0 and "exists, kept: hillab.yaml" in r.output
    assert (tmp_path / "lab" / "stations.yaml").exists()


@pytest.mark.parametrize("extra", [["--board", "nrf52840dk/nrf52840"], ["--chip", "esp32c3"]])
def test_init_emulated_refuses_a_board(tmp_path, extra):
    from typer.testing import CliRunner

    from hillab.cli import app

    r = CliRunner().invoke(app, ["init", str(tmp_path), "--emulated", *extra])
    assert r.exit_code == 2 and not list(tmp_path.iterdir())


def _idf_project(root, defaults=""):
    (root / "CMakeLists.txt").write_text("include($ENV{IDF_PATH}/tools/cmake/project.cmake)\n")
    if defaults:
        (root / "sdkconfig.defaults").write_text(defaults)


@pytest.mark.parametrize("unit", [False, True])
def test_init_emulated_for_an_esp_idf_project(tmp_path, unit, monkeypatch):
    from typer.testing import CliRunner

    from hillab.cli import app
    from hillab.station.providers import esp_qemu

    monkeypatch.setattr(esp_qemu, "find_qemu", lambda chip: None)
    _idf_project(tmp_path)
    if unit:
        (tmp_path / "test").mkdir()
        _idf_project(tmp_path / "test")
    r = CliRunner().invoke(app, ["init", str(tmp_path), "--emulated", "--chip", "esp32s3"])
    assert r.exit_code == 0, r.output
    assert "hillab run" in r.output and not (tmp_path / "lab").exists()
    assert "idf_tools.py install qemu-xtensa" in r.output
    monkeypatch.setattr(esp_qemu, "find_qemu", lambda chip: "/opt/qemu")
    lp = load_plan(tmp_path)
    check_plan(lp)
    assert [d.code for d in lp.diagnostics] == []
    want = ["build:app:esp32s3", "test:smoke:emu:esp32s3"]
    if unit:
        want += ["build:unit:esp32s3", "test:unit:emu:esp32s3"]
    assert sorted(j.key for j in compile_plan(lp.plan, "manual").jobs) == sorted(want)


def test_init_emulated_refuses_a_chip_qemu_doesnt_have(tmp_path):
    import click
    from typer.testing import CliRunner

    from hillab.cli import app

    _idf_project(tmp_path, 'CONFIG_IDF_TARGET="esp32c6"\n')
    before = sorted(tmp_path.iterdir())
    r = CliRunner().invoke(app, ["init", str(tmp_path), "--emulated"])
    out = click.unstyle(r.output)  # coloured on GitHub's runners
    assert r.exit_code == 2 and "no esp32c6" in out and "--builds-only" in out
    assert sorted(tmp_path.iterdir()) == before  # nothing written


def test_an_esp_idf_build_runs_in_qemu_and_on_a_board(tmp_path):
    """QEMU can run it, but it isn't QEMU's: a lab variant still gets the chip."""
    (tmp_path / "hillab.yaml").write_text(
        """\
schema_version: "1"
name: x
defaults: { toolchain: "esp-idf@v6.1", timeout: 10m }
builds:
  - { id: app, system: esp-idf, source: ., targets: [esp32c3, esp32c6] }
tests:
  - id: smoke
    build: app
    runner: hillab
    entry: tests/smoke.py:test
    variants: { emu: { provider: qemu }, hw: { provider: lab } }
events: { manual: {} }
"""
    )
    (tmp_path / "s.yaml").write_text(
        """\
lab: l
stations:
  - id: a
    devices: [{ target: esp32c3_devkitc/esp32c3, flash: { driver: esptool, port: /x, chip: esp32c3 } }]
"""
    )
    plan = load_plan(tmp_path).plan
    jobs = compile_plan(plan, "manual", Inventory.load(tmp_path / "s.yaml")).jobs
    assert sorted(j.key for j in jobs if j.kind == "test") == [
        "test:smoke:emu:esp32c3",
        "test:smoke:hw:esp32c3",
    ]


def test_example_project_checks_clean():
    from tests.conftest import FIXTURES

    example = FIXTURES.parents[1] / "examples" / "zephyr-hil-demo"
    lp = load_plan(example)
    check_plan(lp, Inventory.load(example / "lab"))
    assert lp.ok, [str(d) for d in lp.diagnostics]


def test_githook_enqueues(tmp_path):
    import subprocess

    from hillab.git.githook import install

    bare = tmp_path / "repo.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    hook = install(bare)
    text = hook.read_text()
    assert hook.stat().st_mode & 0o111 and "enqueue" in text and "refs/tags/*) event=tag" in text


def test_check_test_measurement_gates(tmp_path):
    def diags(gates: str, events: str = "events:\n  push:\n    run: [smoke]\n"):
        lp = load_plan(write_plan(tmp_path, BASE + "gates:\n" + gates + events))
        check_plan(lp)
        return {(d.severity, d.code) for d in lp.diagnostics} - {("warning", "no_inventory")}

    ok = '  - id: drift\n    measurement: boot.boot_time\n    test: smoke\n    rule: "delta_pct <= 10"\n'
    assert diags(ok) == set()
    # a test's measurement without the test, a test that doesn't exist
    assert ("error", "gate_test") in diags(ok.replace("    test: smoke\n", ""))
    assert ("error", "gate_tests") in diags(ok.replace("test: smoke", "test: nope"))
    # an event that doesn't run the test: nothing to compare there, a warning
    assert diags(ok, "events:\n  push:\n    run: []\n") == {("warning", "gate_scope")}
    # 'test' belongs to measurement gates
    lp = load_plan(
        write_plan(
            tmp_path,
            BASE + "gates:\n  - id: g\n    tests: [smoke]\n    test: smoke\n    rule: passed\n",
        )
    )
    assert not lp.ok


RUNTIME_PLAN = """\
schema_version: "1"
name: demo
defaults:
  runtime: {defaults}
builds:
  - id: sim
    targets: [native_sim, qemu_cortex_m3]
    command: "true"
    {build_runtime}
tests:
  - id: pair
    build: sim
    entry: tests/pair.py:test
    variants:
      sim: {{ provider: native_sim{variant_runtime} }}
      emu: {{ provider: qemu, target: qemu_cortex_m3 }}
"""
PINNED = "ghcr.io/embeddedcontainers/zephyr:posix-1.0.1SDK@sha256:" + "a" * 64


def _runtime_plan(tmp_path, defaults="host", build_runtime="", variant_runtime=""):
    return load_plan(
        write_plan(
            tmp_path,
            RUNTIME_PLAN.format(
                defaults=defaults, build_runtime=build_runtime, variant_runtime=variant_runtime
            ),
        )
    )


def test_runtime_defaults_and_overrides(tmp_path):
    """Decision 0008: a job runs in its build's or variant's runtime, else the default's."""
    lp = _runtime_plan(tmp_path, defaults=f"{{ image: {PINNED!r} }}")
    check_plan(lp)
    assert "runtime_unpinned" not in codes(lp) and "runtime_mismatch" not in codes(lp)
    assert lp.plan is not None
    graph = compile_plan(lp.plan, "manual", None, Filters())
    images = {j.key: j.runtime.image if j.runtime else None for j in graph.jobs}
    assert set(images.values()) == {PINNED}, images


def test_runtime_engine_is_one_the_container_module_knows(tmp_path):
    lp = _runtime_plan(tmp_path, defaults=f"{{ image: {PINNED!r}, engine: podman }}")
    assert lp.ok and lp.plan is not None
    lp = _runtime_plan(tmp_path, defaults=f"{{ image: {PINNED!r}, engine: nerdctl }}")
    assert not lp.ok
    text = " ".join(d.message for d in lp.diagnostics)
    assert "unknown container engine 'nerdctl' (known: docker, podman)" in text


def test_runtime_images_are_pinned(tmp_path):
    lp = _runtime_plan(tmp_path, defaults="{ image: ghcr.io/embeddedcontainers/zephyr:posix }")
    check_plan(lp)
    assert "runtime_unpinned" in codes(lp)
    # a local image's id (built here, never pushed) is content-addressed too
    lp = _runtime_plan(tmp_path, defaults="{ image: 'sha256:" + "d" * 64 + "' }")
    check_plan(lp)
    assert "runtime_unpinned" not in codes(lp)


def test_a_simulator_runs_in_its_builds_runtime(tmp_path):
    """A native_sim binary runs where it was built; a qemu test may run elsewhere (QEMU runs a
    firmware image, not a host binary)."""
    lp = _runtime_plan(tmp_path, build_runtime=f"runtime: {{ image: {PINNED!r} }}")
    check_plan(lp)
    mismatched = [d for d in lp.diagnostics if d.code == "runtime_mismatch"]
    assert len(mismatched) == 1 and "pair:sim" in str(mismatched[0]), mismatched
    lp = _runtime_plan(
        tmp_path,
        build_runtime=f"runtime: {{ image: {PINNED!r} }}",
        variant_runtime=f", runtime: {{ image: {PINNED!r} }}",
    )
    check_plan(lp)
    assert "runtime_mismatch" not in codes(lp)


def test_share_lease_warns_only_where_nothing_is_leased(tmp_path):
    def warnings(text):
        lp = load_plan(write_plan(tmp_path, text))
        check_plan(lp)
        return [d.code for d in lp.diagnostics if d.severity == "warning"]

    shared = BASE.replace(
        "    entry: tests/smoke.py:test\n",
        "    entry: tests/smoke.py:test\n    share_lease: true\n",
    )
    assert "share_lease_unused" not in warnings(shared)  # it has a lab variant
    lab_line = next(ln for ln in shared.splitlines() if "provider: lab" in ln)
    assert "share_lease_unused" in warnings(shared.replace(lab_line + "\n", ""))


def _zephyr_wanting(root, version: str):
    """A Zephyr checkout whose cmake/modules/python.cmake asks for ``version``."""
    z = root / "zephyr"
    (z / "cmake" / "modules").mkdir(parents=True)
    (z / "cmake" / "modules" / "python.cmake").write_text(
        f"# ...\nset(PYTHON_MINIMUM_REQUIRED {version})\n"
    )
    return z


def test_zephyrs_python_minimum_is_read_from_its_cmake(tmp_path, monkeypatch):
    from hillab.build.systems import zephyr_python_minimum, zephyr_python_problem

    z = _zephyr_wanting(tmp_path, "3.12")
    assert zephyr_python_minimum(z) == (3, 12)
    assert zephyr_python_minimum(tmp_path / "nowhere") is None
    monkeypatch.setenv("ZEPHYR_BASE", str(z))
    assert zephyr_python_problem(tmp_path, running=(3, 12, 0)) is None
    assert zephyr_python_problem(tmp_path, running=(3, 13, 1)) is None
    why = zephyr_python_problem(tmp_path, running=(3, 11, 9))
    assert why and "3.11" in why and "3.12 or later" in why


def test_check_warns_when_the_python_is_older_than_the_zephyr_wants(tmp_path, monkeypatch):
    """`hillab check` says so before a build fails on it (found walking the quickstart: the
    README said 3.11+, Zephyr 4.5 wants 3.12)."""
    from typer.testing import CliRunner

    from hillab.cli import app

    newer = ".".join(map(str, (sys.version_info[0], sys.version_info[1] + 1)))
    monkeypatch.setenv("ZEPHYR_BASE", str(_zephyr_wanting(tmp_path, newer)))
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "CMakeLists.txt").write_text("")
    (tmp_path / "app" / "prj.conf").write_text("")
    assert CliRunner().invoke(app, ["init", str(tmp_path), "--no-detect"]).exit_code == 0
    r = CliRunner().invoke(app, ["check", str(tmp_path)])
    assert "zephyr_python" in r.output and f"needs {newer} or later" in r.output, r.output
