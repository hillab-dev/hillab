"""``resolve_inventory``: where a command finds its inventory."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from hillab.cli.common import resolve_inventory

FIXTURES = Path(__file__).parent.parent / "fixtures"


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs file modes, not root")
def test_an_unreadable_working_directory_has_no_lab(tmp_path: Path) -> None:
    """A build agent in a container started in a directory its user can't read (the image's
    0700 home, owned by another uid): no ./lab, and no PermissionError."""
    locked = tmp_path / "locked"
    (locked / "lab").mkdir(parents=True)
    locked.chmod(0)
    try:
        assert resolve_inventory(None, None, locked, with_agents=False) is None
    finally:
        locked.chmod(0o700)


def test_a_lab_in_the_working_directory_is_found(tmp_path: Path) -> None:
    shutil.copytree(FIXTURES / "fake_lab", tmp_path / "lab")
    inv = resolve_inventory(None, None, tmp_path, with_agents=False)
    assert inv is not None and inv.stations
