"""Yocto, for real: examples/yocto-qemu built with kas, then its ptests and oeqa in QEMU. What the
Yocto Project has already built comes from its public sstate mirror, so this doesn't take a first
build's hours. Needs Linux, Docker or Podman, and tens of GB of disk."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).parents[2] / "examples" / "yocto-qemu"
KAS = "kas: kas/qemuarm64.yml"


@pytest.mark.e2e_qemu
@pytest.mark.timeout(5 * 3600)
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="bitbake runs on Linux")
def test_the_yocto_example_runs_without_a_board(tmp_path, monkeypatch):
    if not (shutil.which("docker") or shutil.which("podman")):
        pytest.skip("needs Docker or Podman")
    project = tmp_path / "yocto-qemu"
    shutil.copytree(EXAMPLE, project)
    plan = project / "hillab.yaml"
    text = plan.read_text()
    assert text.count(KAS) == 1
    plan.write_text(text.replace(KAS, f"{KAS}:kas/sstate-mirror.yml"))
    home = tmp_path / "home"
    monkeypatch.setenv("HILLAB_HOME", str(home))

    run = "from hillab.cli import app; app()"
    p = subprocess.run(
        [sys.executable, "-c", run, "run", "--only", "emulated"],
        cwd=project,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    print(p.stdout)
    if p.returncode != 0:
        # this runs in CI, where the results are gone afterwards
        for log in sorted((home / "results").rglob("*.log")):
            print(f"===== {log.relative_to(home)}")
            print("\n".join(log.read_text(errors="replace").splitlines()[-80:]))
    assert p.returncode == 0
    for test in ("ptest", "oeqa"):
        assert f"PASS test:{test}:qemu" in p.stdout
