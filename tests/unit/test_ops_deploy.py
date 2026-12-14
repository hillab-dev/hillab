"""The shell in deploy/systemd's backup unit, run with bash (systemd-analyze runs in CI)."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

UNIT = Path(__file__).resolve().parents[2] / "deploy" / "systemd" / "jigworks-backup.service"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def script(key: str) -> str:
    """The ``bash -c`` script of the unit's ``key=`` line, as systemd hands it to bash."""
    lines = UNIT.read_text().splitlines()
    i = next(n for n, x in enumerate(lines) if x.startswith(f"{key}=/bin/bash"))
    text = lines[i]
    while text.endswith("\\"):
        i += 1
        text = text[:-1] + "\n" + lines[i]
    body = text.split(" -c '", 1)[1]
    assert body.endswith("'")
    return body[:-1].replace("$$", "$").replace("%%", "%")


def run(key: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script(key)],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        timeout=30,
    )


def touch(p: Path, age_s: float) -> Path:
    p.write_text("x")
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


def test_rotation_keeps_the_newest_finished_archives(tmp_path):
    for i in range(5):
        touch(tmp_path / f"jigworks-2026-12-0{i + 1}.tgz", 3600 * (10 - i))
    touch(tmp_path / "jigworks-2026-12-06.tgz.age", 60)
    fresh = touch(tmp_path / "jigworks-2026-12-07.tgz.partial", 10)  # being written
    stale = touch(tmp_path / "jigworks-2026-11-01.tgz.age.partial", 2 * 86400)
    other = touch(tmp_path / "notes.txt", 10 * 86400)
    r = run("ExecStartPost", {"BACKUP_DIR": str(tmp_path), "KEEP": "3"})
    assert r.returncode == 0, r.stderr
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == [
        "jigworks-2026-12-04.tgz",
        "jigworks-2026-12-05.tgz",
        "jigworks-2026-12-06.tgz.age",
        fresh.name,
        other.name,
    ]
    assert not stale.exists()


def test_rotation_with_fewer_archives_than_keep_removes_nothing(tmp_path):
    touch(tmp_path / "jigworks-a.tgz", 10)
    r = run("ExecStartPost", {"BACKUP_DIR": str(tmp_path), "KEEP": "14"})
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "jigworks-a.tgz").exists()


@pytest.mark.parametrize("keep", ["0", "", "-1", "x", "1x"])
def test_keep_must_be_one_or_more(keep):
    r = run("ExecStartPre", {"KEEP": keep})
    assert r.returncode == 1 and "must be 1 or more" in r.stderr


def test_keep_one_is_fine():
    assert run("ExecStartPre", {"KEEP": "1"}).returncode == 0
