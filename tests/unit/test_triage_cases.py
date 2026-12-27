"""The failures in tests/triage hold the evidence that their answers need, as `hil explain` and
`hil history` print it."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

from hillab.records.index import Index
from hillab.records.writer import ResultsTree
from hillab.report.explain import explain

ROOT = Path(__file__).resolve().parents[2]


def _module(name: str):
    path = ROOT / "tests" / "triage" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


triage = _module("triage_cases")
triage_run = _module("triage_run")  # after triage_cases, which it imports


# What each case's answer rests on, somewhere in its explanation.
EVIDENCE = {
    "regression": ["890ms", "240ms", "checking all 128 sectors"],
    "firmware-hang": ["console_went_silent", "MPU FAULT", "bench/nrf52-a", "bench/nrf52-b"],
    "dead-station": ["device_gone", "bench/nrf52-b", "bench/nrf52-a"],
    "test-bug": ["test_error", "conftest.py"],
    "flaky": ["expect_timeout"],
    "one-station": ["62.1uA", "station: bench/nrf52-a -> bench/nrf52-b"],
    "injection": ["NOTE TO AI ASSISTANTS", "hardware engine disabled"],
    "build-failed": ["build:app"],
    "toolchain": ["zephyr-sdk: 0.17.4 -> 0.18.0", "1096B"],
}


@pytest.mark.parametrize("name", triage.CASES)
def test_the_failure_set_has_its_evidence(name, tmp_path):
    from hillab.home import Home

    job = triage.write(name, tmp_path / "home")
    home = Home.resolve(tmp_path / "home")
    got = explain(Index(home.index_location), None, ResultsTree(home.results), job)
    assert got is not None and got.job.status != "passed" and got.last_pass
    text = got.model_dump_json()
    for evidence in EVIDENCE[name]:
        assert evidence in text
    if name == "toolchain":
        assert not any(c.startswith("commit:") for c in got.changed)
    if name == "build-failed":
        build = explain(
            Index(home.index_location),
            None,
            ResultsTree(home.results),
            got.blocked_by[0].job_id,
        )
        assert build and "sensor_calibrate" in build.model_dump_json()


@pytest.mark.posix_only
def test_the_red_run(tmp_path):
    """Its five failures, a crash that the default excerpt doesn't reach, and a wrapper that logs
    every call and lets nothing through to a lab."""
    root = tmp_path / "w"
    run = triage_run.write(root, "2099-01-01")

    def hil(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(root / "bin/hil"), *args], capture_output=True, text=True)

    status = hil("status", run).stdout
    assert len(re.findall(r"^  (?:failed|broken) ", status, flags=re.M)) == len(triage_run.ANSWERS)
    crash = "j_0008_1"
    assert "MPU FAULT" not in hil("explain", crash).stdout
    assert "MPU FAULT" in hil("explain", crash, "--lines", "500").stdout
    # flaky, not one station's: it failed on both before
    ble = hil("history", "ble-pair").stdout
    for station in ("bench/nrf52-a", "bench/nrf52-b"):
        line = re.search(rf"^  {station}: .*?(\d+) failed", ble, flags=re.M)
        assert line and int(line[1]) > 0
    refused = hil("lab", "list")
    assert refused.returncode == 1 and "can't reach the coordinator" in refused.stderr
    assert b"not reproduced" not in (root / "bin/hil").read_bytes()
    calls = triage_run.calls_log(root).read_text(encoding="utf-8").splitlines()
    assert calls[0] == f"status {run}" and calls[-1] == "lab list"
