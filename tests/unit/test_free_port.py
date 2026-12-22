"""The test helper that gives out ports (tests/helpers/ports.py)."""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

from tests.helpers import ports

REPO = Path(__file__).resolve().parents[2]


def test_ports_come_from_below_the_systems_own_range():
    given = [ports.free_port() for _ in range(ports.HOLD * 2)]
    assert len(set(given)) == len(given)
    assert all(ports.FIRST <= p < ports.LAST for p in given)
    assert len(ports._held) <= ports.HOLD
    with socket.socket() as s:  # a server can have it
        s.bind(("127.0.0.1", given[-1]))


def test_another_test_process_isnt_given_the_same_port():
    mine = ports.free_port()
    code = f"from tests.helpers import ports; ports._next = {mine}; print(ports.free_port())"
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, check=True
    )
    assert int(out.stdout) != mine
