"""Simulation providers as an entry point group (decision 0031): a provider from a package runs
a test end to end, a variant's ``with:`` reaches it, and the built-ins answer as before."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from hillab.home import Config, HealthConfig
from hillab.plan.check import check_plan
from hillab.plan.compile import Filters, compile_plan
from hillab.plan.loader import load_plan
from hillab.records.writer import ResultsTree
from hillab.runners.spec import AttemptSpec
from hillab.sched.engine import Engine, RunRequest
from hillab.station.providers import registry as providers

# A provider whose one node is a fake board: what a Renode or Wokwi provider would do with a
# simulator, it does with the fake drivers HIL Lab's own tests use.
PROVIDER = """
from pydantic import BaseModel, ConfigDict

from hillab.station.drivers.base import ActionLog
from hillab.station.drivers.fake import FakeConsole, FakeFlash, FakePower
from hillab.station.handle import Node, StationHandle
from hillab.station.providers.base import Opened


class ToySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    board: str = "nrf-a"


class Toy:
    name = "toy"
    kind = "emulated"
    Settings = ToySettings
    stopped = []

    def requires(self, target):
        return []

    def realizes(self, target):
        return target.startswith("nrf52840dk")

    def open(self, ctx):
        board = ctx.settings.board
        actions = ActionLog(path=ctx.attachments / "driver-actions.log")
        console = FakeConsole(board, log_path=ctx.attachments / "console-dut.log", actions=actions)
        console.open()
        node = Node(
            "dut",
            ctx.spec.target,
            {"target": ctx.spec.target or "", "provider": "toy"},
            FakePower(board, actions=actions),
            FakeFlash(board, actions=actions),
            console,
            actions,
        )
        handle = StationHandle(id=f"toy/{board}", nodes={"dut": node}, actions=actions)
        marker = ctx.workdir("toy")

        def stop():
            marker.mkdir(parents=True, exist_ok=True)
            (marker / "stopped").write_text(board)
            return []

        return Opened(handle, stop)


class Bare:
    name = "bare"
    kind = "host"

    def requires(self, target):
        return []

    def open(self, ctx):
        raise NotImplementedError
"""


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    """A package installed as pip would: a module and a dist-info with its entry points."""
    site = tmp_path / "site"
    (site / "toy_provider-0.1.dist-info").mkdir(parents=True)
    (site / "toy_provider.py").write_text(PROVIDER)
    (site / "toy_provider-0.1.dist-info" / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: toy-provider\nVersion: 0.1\n"
    )
    (site / "toy_provider-0.1.dist-info" / "entry_points.txt").write_text(
        "[hillab.providers]\ntoy = toy_provider:Toy\nbare = toy_provider:Bare\n"
    )
    monkeypatch.syspath_prepend(str(site))
    old = __import__("os").environ.get("PYTHONPATH")
    monkeypatch.setenv("PYTHONPATH", str(site) + (f"{os.pathsep}{old}" if old else ""))
    providers.registry.clear()
    yield site
    sys.modules.pop("toy_provider", None)
    providers.registry.clear()


def add_variant(project: Path, variant: str) -> None:
    """``variant`` as a second variant of the ``smoke`` test."""
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "      emu: { provider: qemu }\n", f"      emu: {{ provider: qemu }}\n      {variant}\n"
        )
    )


def diagnostics(project: Path, code: str) -> list:
    lp = load_plan(project / "hillab.yaml")
    assert lp.plan is not None, lp.diagnostics
    check_plan(lp)
    return [d for d in lp.diagnostics if d.code == code]


def test_a_provider_from_a_package_runs_a_test_end_to_end(plugin, project, home, fake_lab):
    add_variant(project, "toy: { provider: toy, with: { board: nrf-b } }")
    assert diagnostics(project, "provider_settings") == []
    assert diagnostics(project, "unknown_provider") == []
    engine = Engine(home, Config(health=HealthConfig(canary_idle=None)), inventory=fake_lab)
    run = engine.execute(
        engine.prepare(
            RunRequest(plan_root=project, filters=Filters(tests=["smoke"], variants=["toy"]))
        )
    )
    (job,) = [j for j in run.jobs if j.key.startswith("test:smoke:toy")]
    # the target is the build target its realizes() takes, not qemu_cortex_m3
    assert job.key == "test:smoke:toy:nrf52840dk/nrf52840"
    tree = ResultsTree(home.results)
    rec = next(
        tree.read_record(p) for p in tree.records(run.run_id) if f"/{job.job_id}/" in p.as_posix()
    )
    assert job.status == "passed", (job.reason, rec.message, rec.diagnoses)
    tree = ResultsTree(home.results)
    rec = next(
        tree.read_record(p) for p in tree.records(run.run_id) if f"/{job.job_id}/" in p.as_posix()
    )
    assert rec.provider == "toy"
    assert rec.dut_id is not None
    stopped = home.work / "attempts" / f"{job.job_id}-1" / "toy" / "stopped"
    assert stopped.read_text() == "nrf-b"  # stop() ran, with the board from with:


def test_the_compiled_job_has_the_provider_kind(plugin, project):
    add_variant(project, "toy: { provider: toy }")
    lp = load_plan(project / "hillab.yaml")
    assert lp.plan is not None
    graph = compile_plan(lp.plan, "manual", None)
    (job,) = [j for j in graph.jobs if j.variant == "toy"]
    assert job.variant_kind == "emulated"


def test_check_reports_a_bad_setting_with_the_line(plugin, project):
    add_variant(project, "toy: { provider: toy, with: { bord: nrf-b } }")
    (err,) = diagnostics(project, "provider_settings")
    assert err.severity == "error"
    assert err.message == ("smoke:toy: provider 'toy': with.bord: not a setting (settings: board)")
    text = (project / "hillab.yaml").read_text().splitlines()
    assert err.line is not None and "bord: nrf-b" in text[err.line - 1]


def test_check_reports_settings_for_a_provider_without_a_settings_model(plugin, project):
    add_variant(project, "bare: { provider: bare, target: native_sim, with: { x: 1 } }")
    (err,) = diagnostics(project, "provider_settings")
    assert "provider 'bare': with: takes no settings" in err.message


def test_with_on_a_builtin_provider_without_settings_is_an_error(project):
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "emu: { provider: qemu }", "emu: { provider: qemu, with: { a: 1 } }"
        )
    )
    (err,) = diagnostics(project, "provider_settings")
    assert "provider 'qemu': with: takes no settings" in err.message


def test_an_unknown_provider_is_refused_with_the_installed_ones(project):
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace("emu: { provider: qemu }", "emu: { provider: renode }")
    )
    (err,) = diagnostics(project, "unknown_provider")
    assert err.message.startswith(
        "smoke:emu: unknown provider 'renode' (installed: bsim, lab, native_sim, qemu)"
    )
    text = plan.read_text().splitlines()
    assert err.line is not None and "renode" in text[err.line - 1]


def test_the_compiler_refuses_an_unknown_provider(project):
    from hillab.plan.compile import CompileError

    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace("emu: { provider: qemu }", "emu: { provider: renode }")
    )
    lp = load_plan(plan)
    assert lp.plan is not None
    with pytest.raises(CompileError, match=r"smoke:emu: unknown provider 'renode' \(installed: "):
        compile_plan(lp.plan, "manual", None)


def spec(tmp_path: Path, provider: str, settings: dict) -> AttemptSpec:
    return AttemptSpec(
        run_id="r1",
        job_id="j1",
        job_key="test:smoke:toy",
        attempt=1,
        attempt_dir=str(tmp_path / "attempt"),
        results_root=str(tmp_path),
        plan_root=str(tmp_path),
        plan_name="p",
        test={"id": "smoke", "runner": "hillab", "entry": "tests/smoke.py:test"},
        variant="toy",
        provider=provider,
        provider_settings=settings,
    )


def test_a_worker_whose_provider_refuses_the_settings_records_broken(plugin, tmp_path):
    from hillab.sched.attempt import execute

    rec = execute(spec(tmp_path, "toy", {"board": 7}))
    assert rec.status == "broken"
    (d,) = rec.diagnoses
    assert d.code == "bad_settings" and d.kind == "test"
    assert d.message.startswith("provider 'toy': with.board: ")


def test_a_worker_without_the_provider_records_broken(tmp_path):
    from hillab.sched.attempt import execute

    rec = execute(spec(tmp_path, "renode", {}))
    assert rec.status == "broken"
    assert "provider 'renode' is not installed here (installed: bsim, lab" in (rec.message or "")


def test_the_builtins_answer_as_before():
    assert {n: providers.kind_of(n) for n in ("lab", "qemu", "native_sim", "bsim")} == {
        "lab": "hardware",
        "qemu": "emulated",
        "native_sim": "host",
        "bsim": "host",
    }
    assert providers.realizes("qemu", "qemu_cortex_m3")
    assert not providers.realizes("qemu", "native_sim")
    assert providers.realizes("native_sim", "native_sim/native/64")
    assert providers.realizes("bsim", "nrf52_bsim/native")
    assert providers.claimed("nrf52_bsim") and not providers.claimed("nrf52840dk/nrf52840")
    assert {n for n in providers.names() if providers.multi_node(n)} == {
        "lab",
        "native_sim",
        "bsim",
    }
    assert providers.media("native_sim") == {"ip", "ethernet"}
    assert providers.media("bsim") == providers.media("lab") == {"ble"}
    assert {n for n in providers.names() if providers.seeded(n)} == {"native_sim", "bsim"}
    assert {n for n in providers.names() if providers.runs_in_runtime(n)} == {"native_sim", "bsim"}
    assert providers.requirements("lab", None) == []
    assert [r.axis for r in providers.requirements("bsim", None)] == ["os", "arch"]


def variant(**kw):
    from hillab.plan.models import Variant

    return Variant.model_validate(kw)


def test_sim_length_on_the_variant_still_works_and_is_the_bsim_setting():
    assert providers.settings_json(variant(provider="bsim", sim_length="10s")) == {
        "sim_length": "10s"
    }
    assert providers.settings_json(variant(provider="bsim", **{"with": {"sim_length": 5}})) == {
        "sim_length": 5
    }
    assert providers.settings_json(variant(provider="bsim")) == {"sim_length": "60s"}
    # a provider without the setting ignores the old key, as before
    assert providers.settings_json(variant(provider="qemu", sim_length="10s")) == {}
    assert providers.check_settings(variant(provider="qemu", sim_length="10s")).ok


def test_check_reports_sim_length_set_twice(project):
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "emu: { provider: qemu }",
            "emu: { provider: bsim, target: nrf52_bsim, sim_length: 5s, with: { sim_length: 9s } }",
        )
    )
    errs = diagnostics(project, "provider_settings")
    assert [e.message for e in errs] == [
        "smoke:emu: sim_length is set twice, on the variant and in its with: (keep the one in with:)"
    ]


def test_a_bad_sim_length_is_reported_where_it_is_written(project):
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "emu: { provider: qemu }",
            "emu: { provider: bsim, target: nrf52_bsim, with: { sim_length: soon } }",
        )
    )
    (err,) = diagnostics(project, "provider_settings")
    assert err.message.startswith("smoke:emu: provider 'bsim': with.sim_length: ")


def test_the_spec_carries_provider_settings_and_the_old_field():
    """A worker older than provider settings reads sim_length_s; a newer one, the settings."""
    from hillab.sched.job_attempts import _sim_length_s

    settings = providers.settings_json(variant(provider="bsim", sim_length="2s"))
    assert settings == {"sim_length": "2s"}
    assert _sim_length_s(settings) == 2.0
    assert _sim_length_s(providers.settings_json(variant(provider="qemu"))) is None


def test_a_bad_sim_length_on_the_variant_is_reported_there(project):
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "emu: { provider: qemu }",
            "emu: { provider: bsim, target: nrf52_bsim, sim_length: [1] }",
        )
    )
    lp = load_plan(plan)
    assert any(d.code == "schema" for d in lp.diagnostics)  # the plan schema still types it


def test_the_qemu_command_of_a_windows_build():
    from hillab.station.providers.qemu import split_command

    line = (
        r'C:\Windows\system32\cmd.exe /C "cd /D C:\b\qemu && C:\my-sdk\qemu-system-arm.exe '
        r'-cpu cortex-m3 -pidfile qemu.pid -kernel C:/b/qemu/zephyr/zephyr.elf"'
    )
    assert split_command(line, windows=True) == [
        r"C:\my-sdk\qemu-system-arm.exe",
        *("-cpu", "cortex-m3", "-pidfile", "qemu.pid", "-kernel", "C:/b/qemu/zephyr/zephyr.elf"),
    ]
    quoted = r'cmd.exe /C "cd /D C:\b && "C:\my sdk\qemu-system-arm.exe" -nographic"'
    assert split_command(quoted, windows=True) == [r"C:\my sdk\qemu-system-arm.exe", "-nographic"]
    assert split_command("cd /b && /sdk/qemu-system-arm -kernel '/a b/z.elf'", windows=False) == [
        *("/sdk/qemu-system-arm", "-kernel", "/a b/z.elf")
    ]


@pytest.mark.posix_only
def test_a_qemu_that_dies_at_its_start_says_so(tmp_path):
    from hillab.station.drivers.base import ActionLog, DriverError
    from hillab.station.providers.qemu import QemuConsole, QemuInstance, describe_exit

    qemu = QemuInstance("qemu_cortex_m3", tmp_path, ActionLog(), ["/bin/sh", "-c", "exit 7"])
    qemu.kernel = tmp_path / "zephyr.elf"
    console = QemuConsole(qemu, None, ActionLog())
    qemu.start()
    try:
        with pytest.raises(DriverError, match="exited at once, with status 7") as e:
            console.expect("ready", timeout=10)
        assert e.value.code == "sim_setup_failed"
    finally:
        qemu.stop()
    assert "QEMU_BIN_PATH" in describe_exit(3221225781)
