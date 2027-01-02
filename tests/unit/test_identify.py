"""`hillab lab identify`: which of a board's ports is its console."""

from __future__ import annotations

import pytest

from hillab.station import identify as ident
from hillab.station import ports
from hillab.station.drivers.base import ActionLog, Console, DriverError
from hillab.station.drivers.serial import SerialConsole
from hillab.station.handle import Node
from hillab.station.inventory import Device, DriverConfig


class Port(Console):
    """A serial port that prints ``says`` when the board is reset."""

    name = "serial"

    def __init__(self, port, says=b"", refuses=None):
        super().__init__()
        self.port, self.says, self.refuses, self.resets = port, says, refuses, 0
        self._serial = object()

    def _open(self):
        if self.refuses:
            raise DriverError(self.refuses)
        self._feed(b"old output\n")

    def pulse_reset(self):
        self.resets += 1

    def pause(self): ...
    def resume(self): ...


class Flash:
    name = "probe"

    def __init__(self, board):
        self.board = board

    def reset(self):
        for p in self.board:
            if p.is_open and p.says:
                p._feed(p.says)


def device(console=None, **kw) -> Device:
    return Device(target="nrf54l15dk", console=console, **kw)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(ident.time, "sleep", lambda s: None)
    monkeypatch.setattr(ports, "resolve", lambda spec: spec)


@pytest.fixture
def usb(monkeypatch):
    boards = [("001057", ["/dev/a0", "/dev/a2"]), ("0099", ["/dev/b0"]), (None, ["/dev/c0"])]
    monkeypatch.setattr(ident, "_usb_boards", lambda: boards)
    return boards


def run(monkeypatch, dev, board, others=(), flash=None):
    monkeypatch.setattr(
        "hillab.station.drivers.make",
        lambda slot, cfg, d, actions: next(p for p in board if p.port == cfg.settings["port"]),
    )
    now = dev.console and next(p for p in board if p.port == dev.console.settings["port"])
    node = Node("dut", None, {}, None, flash or Flash(board), now or None, ActionLog())
    return node, ident.identify(node, dev, others, 1)


def test_it_finds_the_second_port(monkeypatch, usb):
    board = [Port("/dev/a0"), Port("/dev/a2", b"\x1b[0m*** Booting Zephyr ***\r\nHello\r\n")]
    dev = device(DriverConfig(driver="serial", port="/dev/a0"), serial="1057")
    node, r = run(monkeypatch, dev, board)
    silent, heard = r["ports"]
    assert (silent["name"], silent["chars"], silent["readable"]) == ("console", 0, False)
    assert heard["lines"] == ["*** Booting Zephyr ***", "Hello"]  # not what came before the reset
    assert ident.suggestion(r) == "console: { driver: serial, port: /dev/a2 }"
    assert r["known"] and r["not_reset"] is None
    assert list(node.consoles) == ["console"] and not board[1].is_open  # given back


def test_two_that_print_get_names_and_the_canarys_is_the_default(monkeypatch, usb):
    board = [Port("/dev/a0", b"net core, a longer line\n"), Port("/dev/a2", b"app core\n")]
    _, r = run(monkeypatch, device(serial="1057"), board)
    assert ident.suggestion(r, "app") == (
        "consoles:\n"
        "  port0: { driver: serial, port: /dev/a0 }\n"
        "  port1: { driver: serial, port: /dev/a2, default: true }"
    )
    assert "a0, default: true" in (ident.suggestion(r) or "")


def test_noise_and_a_busy_port_are_reported(monkeypatch, usb):
    board = [Port("/dev/a0", b"\xff\x80\xfe\x00\x91x"), Port("/dev/a2", refuses="port is busy")]
    _, r = run(monkeypatch, device(serial="1057"), board)
    assert [p["readable"] for p in r["ports"]] == [False, False]
    assert r["ports"][0]["chars"] == 6 and r["ports"][1]["error"] == "port is busy"
    assert ident.suggestion(r) is None


def test_another_stations_port_is_never_opened(usb):
    esp = device(DriverConfig(driver="serial", port="/dev/c0"))
    jlink = device(serial="99")
    assert ident.board_ports(device(serial="1057"), [esp, jlink]) == (["/dev/a0", "/dev/a2"], True)
    # nothing says which is this board's: the ports nobody has
    assert ident.board_ports(device(), [esp, jlink]) == (["/dev/a0", "/dev/a2"], False)
    # one USB device shared by two stations
    half = device(DriverConfig(driver="serial", port="/dev/a0"))
    assert ident.board_ports(device(serial="1057"), [half]) == (["/dev/a2"], True)


def test_an_esp32_is_reset_through_its_own_port(monkeypatch, usb):
    flash = Flash([])
    flash.port = "/dev/c0"
    board = [Port("/dev/c0", b"")]
    dev = device(flash=DriverConfig(driver="esptool", port="/dev/c0"))
    run(monkeypatch, dev, board, flash=flash)
    assert board[0].resets == 1
    assert SerialConsole.candidates(dev, ["/dev/c0", "/dev/x"]) == [
        {"port": "/dev/c0", "dtr": False, "rts": False},
        {"port": "/dev/x"},
    ]


def test_a_board_that_cannot_be_reset_is_only_listened_to(monkeypatch, usb):
    class NoReset(Flash):
        def reset(self):
            raise DriverError("this station has no flash driver")

    board = [Port("/dev/a0"), Port("/dev/a2")]
    _, r = run(monkeypatch, device(serial="1057"), board, flash=NoReset(board))
    assert r["not_reset"] == "this station has no flash driver"


def test_settings_that_hold_a_password_stay_on_the_agent():
    port = "rfc2217://me:secret@host:4000?logging=debug"
    assert ident._shown({"port": port, "token": "x"}) == {"port": "rfc2217://host:4000"}
