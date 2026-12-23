"""``examples/link-quality``: which of a noisy room and bad firmware gets the blame."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from hillab.plan.models import Limit
from hillab.runners.hillab import load_entry
from hillab.testkit.diagnosers import status_from
from hillab.testkit.runner import run_test

from .test_testkit import ctx

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "link-quality"
QUIET = "-95:300,"


class Board:
    """A node whose console answers the example firmware's commands."""

    image = None

    def __init__(self, heard: int, rssi: int, energy: str, failed: int = 0):
        self.heard, self.rssi, self.energy, self.failed = heard, rssi, energy, failed
        self.power = SimpleNamespace(on=lambda: None, off=lambda: None)
        self.console = self
        self.text = "link:~$ "

    def flash(self, image):
        pass

    def send(self, data: bytes):
        _, verb, *args = data.decode().split()
        if verb == "listen":
            self.at = f"channel={args[0]} run={args[1]}"
        frames = ((1 << self.heard) - 1).to_bytes(32, "little").hex()
        self.text = {
            "scan": lambda: f"scanned channel={args[0]} samples=300 failed=0 energy={self.energy};",
            "listen": lambda: f"listening {self.at};",
            "send": lambda: (
                f"sent channel={args[0]} run={args[1]} count={args[2]} failed={self.failed};"
            ),
            "report": lambda: (
                f"heard {self.at} count={self.heard} rssi={self.rssi} frames={frames};"
            ),
        }[verb]()

    def expect(self, pattern, timeout=None):
        m = re.search(pattern, self.text)
        assert m, f"{pattern!r} not in {self.text!r}"
        return m


def judge(tmp_path, a: Board, b: Board, **limits: Limit):
    t = ctx(tmp_path)
    t.node = {"a": a, "b": b}.__getitem__
    t.params = {"channels": [11], "tx_dbm": 0}
    out = run_test(
        load_entry(EXAMPLE, "tests/link.py:test"), t, {"reception": Limit(min="90%"), **limits}
    )
    return status_from(out.diagnoses, out.any_failure), [d.code for d in out.diagnoses]


GOOD = (100, -60, QUIET)


@pytest.mark.parametrize(
    ("b", "status"),
    [
        (GOOD, "passed"),
        ((100, -60, "-95:150,-60:150,"), "passed"),  # noisy, and it got through
        ((80, -60, QUIET), "failed"),
        ((80, -60, "-95:270,-65:30,"), "broken"),  # 10% of samples: up to 30% of frames
        ((60, -60, "-95:270,-65:30,"), "failed"),  # more lost than that explains
        ((80, -30, "-95:270,-65:30,"), "failed"),  # too faint to hurt a -30 dBm signal
        ((0, 0, QUIET), "failed"),  # nothing heard on a quiet channel: a dead radio
        ((0, 0, "-95:150,-60:150,"), "broken"),
    ],
)
def test_the_room_is_blamed_only_for_what_it_can_explain(tmp_path, b, status):
    got, codes = judge(tmp_path, Board(*GOOD), Board(*b))
    assert got == status
    assert ("rf_environment_noisy" in codes) == (status == "broken")


def test_one_direction_the_room_cant_explain_fails_the_attempt(tmp_path):
    noisy = Board(80, -60, "-95:270,-65:30,")
    assert judge(tmp_path, Board(80, -60, QUIET), noisy)[0] == "failed"


def test_frames_the_radio_refused_to_send_are_the_codes_fault(tmp_path):
    status, codes = judge(tmp_path, Board(*GOOD, failed=3), Board(*GOOD))
    assert (status, codes) == ("failed", ["assertion_failed"])


def test_noise_doesnt_excuse_a_signal_below_its_own_limit(tmp_path):
    noisy = Board(80, -70, "-95:270,-65:30,")
    assert judge(tmp_path, Board(*GOOD), noisy)[0] == "broken"
    assert judge(tmp_path, Board(*GOOD), noisy, rssi=Limit(min="-65dBm"))[0] == "failed"
