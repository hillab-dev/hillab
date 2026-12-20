"""The RTT console (decision 0028, D67), against a fake probe link."""

from __future__ import annotations

import threading

import pytest

from hillab.station.drivers import rtt
from hillab.station.drivers.base import DeviceGone, DriverError
from hillab.station.drivers.rtt import RttConsole, pyocd_serial


class Chip:
    """The firmware's side: what it has written up, what it has been sent down."""

    def __init__(self):
        self.out = bytearray()
        self.got = bytearray()
        self.running = threading.Event()  # the control block is there to be found
        self.running.set()
        self.probe = True  # the probe is on USB
        self.links = 0


class Up:
    def __init__(self, chip, link):
        self.chip, self.link = chip, link

    def read(self):
        if self.link.dead:
            raise RuntimeError("memory read failed")  # a reset or power cycle
        data, self.chip.out[:] = bytes(self.chip.out), b""
        return data


class Down:
    def __init__(self, chip):
        self.chip = chip

    def write(self, data):
        self.chip.got += data
        return len(data)


class Link:
    def __init__(self, chip):
        if not chip.probe:  # what _Link raises when pyOCD finds no probe
            raise DriverError("no probe for RTT", code="device_gone")
        if not chip.running.is_set():
            raise RuntimeError("Control block not found")
        chip.links += 1
        self.dead = False
        self.up = [Up(chip, self)]
        self.down = [Down(chip)]

    def close(self):
        self.dead = True


@pytest.fixture
def chip(monkeypatch):
    c = Chip()
    monkeypatch.setattr(rtt, "RETRY_S", 0.01)
    monkeypatch.setattr(RttConsole, "_connect", lambda self: Link(c))
    return c


def test_reads_the_boot_banner_and_sends_down(chip, tmp_path):
    chip.out += b"*** Booting Zephyr OS ***\nHello World!\n"
    con = RttConsole(target="nrf52840", serial="000683612121", log_path=tmp_path / "c.log").open()
    try:
        assert con.expect("Hello World", timeout=2)
        con.send("ping\n")
        assert bytes(chip.got) == b"ping\n"
    finally:
        con.close()
    assert "Hello World" in (tmp_path / "c.log").read_text()


def test_a_reset_is_followed_by_attaching_again(chip):
    con = RttConsole(target="nrf52840").open()
    try:
        assert con.attached.wait(2)
        chip.running.clear()  # the chip resets: reads fail, and there's no block for a moment
        con._link.dead = True
        chip.out += b"Hello again\n"
        chip.running.set()
        assert con.expect("Hello again", timeout=2)
        assert chip.links == 2
    finally:
        con.close()


def test_pause_lets_go_of_the_probe_and_resume_reattaches(chip):
    con = RttConsole(target="nrf52840").open()
    try:
        assert con.attached.wait(2)
        con.pause()
        assert con._link is None and not con.attached.is_set()
        chip.out += b"after flashing\n"
        con.resume()
        assert con.expect("after flashing", timeout=2)
    finally:
        con.close()


def test_sending_with_no_control_block_says_so(chip, monkeypatch):
    chip.running.clear()
    monkeypatch.setattr(rtt, "SEND_TIMEOUT_S", 0.1)
    con = RttConsole(target="nrf52840").open()
    try:
        with pytest.raises(DriverError, match="didn't take input"):
            con._write(b"x")
    finally:
        con.close()


def test_a_pulled_probe_is_device_gone_at_once(chip):
    """Mid-test, after it was attached: device_gone (a station fault) before a test's 2 s
    expect gives up, not a silent console. No grace: GONE_AFTER_S stays at its 10 s."""
    con = RttConsole(target="nrf52840", serial="000683930094").open()
    try:
        assert con.attached.wait(2)
        chip.probe = False  # pulled: reads fail, and pyOCD no longer lists it
        con._link.dead = True
        with pytest.raises(DeviceGone, match=r"probe 683930094 gone \(was attached\)"):
            con.expect("pong", timeout=2)
        with pytest.raises(DeviceGone):
            con.send("ping\n")
    finally:
        con.close()


def test_a_probe_never_seen_is_gone_after_the_grace(chip, monkeypatch):
    monkeypatch.setattr(rtt, "GONE_AFTER_S", 0.2)
    chip.probe = False
    con = RttConsole(target="nrf52840", serial="000683930094").open()
    try:
        with pytest.raises(DeviceGone, match=r"not seen for 0\.2s"):
            con.expect("app ready", timeout=3)
    finally:
        con.close()


def test_a_probe_still_enumerating_is_not_gone(chip, monkeypatch):
    """After power-on a J-Link takes seconds to appear: shorter than GONE_AFTER_S is fine."""
    monkeypatch.setattr(rtt, "GONE_AFTER_S", 1.0)
    chip.probe = False
    con = RttConsole(target="nrf52840").open()
    try:
        threading.Timer(0.3, lambda: setattr(chip, "probe", True)).start()
        chip.out += b"app ready\n"
        assert con.expect("app ready", timeout=3)
    finally:
        con.close()


def test_j_link_serials_lose_their_padding_for_pyocd():
    assert pyocd_serial("000683612121") == "683612121"
    assert pyocd_serial("OA4TWXYSPZLUW") == "OA4TWXYSPZLUW"


def test_flashing_through_the_consoles_probe_borrows_it(chip, tmp_path):
    """The handle pauses an RTT console around a flash on the same probe, as for a shared UART."""
    from hillab.station.drivers.probers import ProbeRsFlash
    from hillab.station.handle import Node

    node = Node.__new__(Node)
    node._console = RttConsole(target="nrf52840", serial="683612121")
    node._flash = ProbeRsFlash(chip="nRF52840_xxAA", probe="1366:1024:000683612121")
    assert node._shares_port()
    node._flash = ProbeRsFlash(chip="nRF52840_xxAA", serial="683930094")
    assert not node._shares_port()


def test_the_console_lets_go_of_the_probe_while_the_boards_power_is_off(chip, monkeypatch):
    """Found on the bench: the reader kept opening the J-Link while a power cycle took it off
    USB, and SEGGER's library crashed the agent."""
    from hillab.station.drivers.base import ActionLog
    from hillab.station.handle import Node, _ConsoleAwarePower

    monkeypatch.setattr(_ConsoleAwarePower, "PROBE_SETTLE_S", 0)
    seen: list[tuple[str, bool]] = []
    con = RttConsole(target="nrf52840").open()

    class Power:
        name = "fakepower"

        def on(self):
            seen.append(("on", con._link is None))

        def off(self):
            seen.append(("off", con._link is None))

        def cycle(self):
            self.off()
            self.on()

    try:
        node = Node("dut", "nrf52840dk", {}, Power(), None, con, ActionLog())
        assert con.attached.wait(2)
        node.power.cycle()
        # the probe was let go before power went off, and not taken back before it returned
        assert seen == [("off", True), ("on", True)]
        chip.out += b"booted again\n"
        assert con.expect("booted again", timeout=2)
    finally:
        con.close()


class Region:
    def __init__(self, start, length, is_ram=True):
        self.start, self.length, self.is_ram = start, length, is_ram


class Block:
    """pyOCD's control block search: found only in the range that holds ``at``."""

    at: int | None = 0x20000410
    searched: list = []

    def __init__(self, address=None, size=None):
        self.address, self.size = address, size

    @classmethod
    def from_target(cls, target, address=None, size=None):
        return cls(address, size)

    def start(self):
        Block.searched.append(self.address)
        if self.address is None:  # pyOCD's default region: the first RAM, SRAMX on an MCXA153
            raise RuntimeError("Control block not found")
        if self.at is None or not (self.address <= self.at < self.address + self.size):
            raise RuntimeError("Control block not found")


class Target:
    memory_map = [
        Region(0x0, 0x20000, is_ram=False),
        Region(0x04000000, 0x2000),
        Region(0x20000000, 0x6000),
    ]


def test_the_control_block_is_found_in_ram_pyocd_does_not_search(monkeypatch):
    """The MCXA153: pyOCD looks in SRAMX only; Zephyr's block is in SRAM."""
    monkeypatch.setattr(Block, "searched", [])
    cb = rtt.find_control_block(Target(), Block)
    assert cb.address == 0x20000000
    assert Block.searched == [None, 0x04000000, 0x20000000]  # never the flash


def test_no_control_block_anywhere_raises_the_first_error(monkeypatch):
    monkeypatch.setattr(Block, "searched", [])
    monkeypatch.setattr(Block, "at", None)
    with pytest.raises(RuntimeError, match="Control block not found"):
        rtt.find_control_block(Target(), Block)


def test_an_image_with_no_rtt_says_so_and_spares_the_board(chip):
    """Dec 20 on the Pi: images built for a UART console ran on the RTT station and were
    `console_silent`, counted against the board. No control block the whole wait: the image's."""
    from hillab.records.models import scope_of
    from hillab.station.drivers.base import ExpectTimeout
    from hillab.testkit.diagnosers import diagnose_exception

    chip.running.clear()  # firmware with no RTT: never a control block
    con = RttConsole(target="nrf52840").open()
    try:
        with pytest.raises(DriverError, match="no RTT control block") as info:
            con.expect("Booting Zephyr", timeout=0.3)
        assert info.value.code == "no_rtt_block"
        d = diagnose_exception(info.value, "run", "run", console_ever_spoke=False)
        assert (d.code, d.kind, d.scope) == ("no_rtt_block", "station", "image")
        assert scope_of("no_rtt_block") == "image"
        # firmware with RTT that says nothing is still a silent console
        chip.running.set()
        with pytest.raises(ExpectTimeout):
            con.expect("Booting Zephyr", timeout=0.3)
    finally:
        con.close()


def test_an_image_fault_does_not_count_against_the_board(tmp_path):
    from hillab.records.models import DiagnosisRecord, TestRecord
    from hillab.sched.stations import StationBook

    book = StationBook(None, tmp_path / "locks")
    book.add("l/a")
    rec = TestRecord(
        test_id="t",
        job_id="j",
        run_id="r",
        started_at="2026-12-20T00:00:00Z",
        status="broken",
        diagnoses=[DiagnosisRecord(code="no_rtt_block", kind="station", message="x")],
    )
    assert book.acquire("l/a", "j", lease=True)
    book.report_job("l/a", rec, True)
    assert book.health("l/a") == 0.0
