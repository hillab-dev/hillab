"""ESP-IDF, for real: `hillab init --emulated` on the demo project, built with ESP-IDF and run in
Espressif's QEMU. Needs both (the espressif/idf image has them)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hillab.build.systems import idf_path
from hillab.station.providers.esp_qemu import find_qemu

DEMO = Path(__file__).parents[2] / "examples" / "esp-idf-demo"

# the demo's own tests, written for a board: its console answers what it's sent
CONSOLE = """
  - id: console
    build: app
    runner: pytest
    entry: tests/hil/test_smoke.py
    variants:
      emu: { provider: qemu }

gates:"""


@pytest.mark.e2e_qemu
@pytest.mark.timeout(900)  # two ESP-IDF builds from nothing
# not the ESP32-S3: in esp_develop_9.2.2 the demo app waits for its PLL's calibration forever
@pytest.mark.parametrize("chip", ["esp32c3", "esp32"])
def test_an_esp_idf_project_runs_without_a_board(tmp_path, monkeypatch, chip):
    if idf_path() is None or find_qemu(chip) is None:
        pytest.skip("needs ESP-IDF and Espressif's QEMU")
    project = tmp_path / "demo"
    shutil.copytree(DEMO, project, ignore=shutil.ignore_patterns("hillab.yaml", "lab", "build"))
    monkeypatch.setenv("HILLAB_HOME", str(tmp_path / "home"))

    def hil(*args: str) -> str:
        run = "from hillab.cli import app; app()"
        p = subprocess.run(
            [sys.executable, "-c", run, *args], cwd=project, capture_output=True, text=True
        )
        assert p.returncode == 0, p.stdout + p.stderr
        return p.stdout

    hil("init", "--emulated", "--chip", chip)
    plan = project / "hillab.yaml"
    plan.write_text(plan.read_text().replace("\ngates:", CONSOLE, 1))
    out = hil("run")
    for job in (f"smoke:emu:{chip}", f"unit:emu:{chip}", f"console:emu:{chip}"):
        assert f"PASS test:{job}" in out, out
    # every Unity test, each a case of the test that ran them
    records = [json.loads(p.read_text()) for p in (tmp_path / "home").rglob("record.json")]
    (unit,) = [r for r in records if r["test_id"] == "demo/unit"]
    assert [c["status"] for c in unit["cases"][0]["children"]] == ["passed"] * 3, unit["cases"]
