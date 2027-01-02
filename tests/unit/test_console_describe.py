"""What a console says it is, for ``lab console``."""

from __future__ import annotations

import pytest

from hillab.station.drivers.base import Console, described
from hillab.station.drivers.serial import SerialConsole


@pytest.mark.parametrize(
    ("port", "said"),
    [
        ("/dev/ttyACM0", "serial /dev/ttyACM0 at 9600 baud"),
        ("socket://10.0.0.5:4001", "serial socket://10.0.0.5:4001 at 9600 baud"),
        (
            "rfc2217://me:secret@10.0.0.5:4001?timeout=3",
            "serial rfc2217://10.0.0.5:4001 at 9600 baud",
        ),
    ],
)
def test_serial_gives_its_port_and_baud_without_a_password(port, said):
    assert described(SerialConsole(port, baud=9600)) == said


def test_serial_says_which_device_a_usb_spec_was():
    con = SerialConsole("usb:0010#1")
    con.device = "/dev/ttyACM1"
    assert described(con) == "serial usb:0010#1 (/dev/ttyACM1) at 115200 baud"


def test_a_driver_without_its_own_line_is_named():
    class Plain(Console):
        name = "plain"

    class Broken(Plain):
        def describe(self):
            raise RuntimeError("no")

    class Rude(Plain):
        def describe(self):
            return "ssh\x1b[2J to\nboard"

    assert described(Plain()) == "plain"
    assert described(Broken()) == "plain"
    assert described(Rude()) == "ssh [2J to board"
