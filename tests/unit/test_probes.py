"""One owner per debug probe (decision 0046): RTT consoles on several channels share a session."""

from __future__ import annotations

import threading
import time

import pytest

from hillab.remote.agent import station_json
from hillab.remote.protocol import consoles_apart, consoles_back
from hillab.sched.leasing import _station_view
from hillab.station import probes
from hillab.station.drivers import rtt
from hillab.station.drivers.base import ActionLog, DeviceGone, DriverError
from hillab.station.drivers.rtt import RttConsole
from hillab.station.handle import Node, open_station
from hillab.station.inventory import Inventory, Station
from hillab.station.presence import _signals


class Chip:
    def __init__(self):
        self.out = [bytearray(), bytearray()]
        self.links, self.open, self.most = 0, 0, 0
        self.probe = self.block = True
        self.searching = threading.Event()


class Channel:
    def __init__(self, link, n):
        self.link, self.n = link, n

    def read(self):
        if self.link.dead:
            raise RuntimeError("no session")
        out = self.link.chip.out[self.n]
        data, out[:] = bytes(out), b""
        return data


class Link:
    def __init__(self, chip, con, gen):
        if not chip.probe:
            raise DriverError("no probe for RTT", code="device_gone")
        self.chip, self.dead = chip, False
        chip.links += 1
        chip.open += 1
        chip.most = max(chip.most, chip.open)
        try:
            while not chip.block:  # a long search of RAM, as find_control_block's
                chip.searching.set()
                if con._closed or gen != con._gen:
                    raise rtt._Stopped
                con._look_for_block()
                con.probe_owner.check()
                time.sleep(0.005)
        except Exception:
            self.close()
            raise
        self.up = [Channel(self, 0), Channel(self, 1)]
        self.down = self.up

    def close(self):
        if not self.dead:
            self.dead = True
            self.chip.open -= 1


@pytest.fixture
def chip(monkeypatch):
    c = Chip()
    monkeypatch.setattr(probes, "_probes", {})
    monkeypatch.setattr(rtt, "RETRY_S", 0.01)
    monkeypatch.setattr(rtt, "TURN_S", 0.01)
    monkeypatch.setattr(RttConsole, "_connect", lambda self, gen: Link(c, self, gen))
    return c


@pytest.fixture
def two(chip):
    cons = [RttConsole(target="t", serial=s, channel=n) for n, s in enumerate(("0010", "10"))]
    yield cons
    for c in cons:
        c.close()
    assert chip.open == 0  # the last one out closed it


def test_two_channels_share_one_session(chip, two):
    for c in two:
        c.open()
    for n, c in enumerate(two):
        chip.out[n] += b"channel %d\n" % n
        c.expect(f"channel {n}", timeout=2)
    assert (chip.links, chip.most) == (1, 1)
    assert "channel 1" not in two[0].output
    two[0].close()  # the other one reads on
    chip.out[1] += b"still here\n"
    two[1].expect("still here", timeout=2)
    assert chip.links == 1


def test_a_reset_has_them_share_the_next_one(chip, two):
    for c in two:
        c.open()
        assert c.attached.wait(2)
    two[0]._link.close()
    for n, c in enumerate(two):
        chip.out[n] += b"again %d\n" % n
        c.expect(f"again {n}", timeout=2)
    assert (chip.links, chip.most) == (2, 1)


def test_a_flash_gets_the_probe_at_once_while_both_search(chip, two):
    chip.block = False
    held = []

    class Flash:
        name, serial = "probe-rs", "10"

        def flash(self, image):
            held.append(chip.open)
            chip.block = True

    node = Node("dut", None, {}, None, Flash(), two[0], ActionLog(), consoles={"b": two[1]})
    for c in two:
        c.open()
    assert chip.searching.wait(2)
    t = time.monotonic()
    with node._port_handover():
        links = chip.links
        node._flash.flash(None)
        assert all(c._link is None for c in two)
    assert held == [0] and time.monotonic() - t < 1
    assert chip.links - links in (0, 1)  # nobody took it between the two pauses
    for c in two:
        assert c.attached.wait(2)


def test_both_say_there_is_no_block_and_both_report_a_pulled_probe(chip, two, monkeypatch):
    monkeypatch.setattr(rtt, "NO_BLOCK_NOTE_S", 0.05)
    chip.block = False
    for c in two:
        c.open()
    deadline = time.monotonic() + 2
    while not all(c._standing for c in two) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert all("no RTT control block" in (c._standing or "") for c in two)
    chip.block = True
    for c in two:
        assert c.attached.wait(2)
    chip.probe = False
    two[0]._link.close()
    for c in two:
        with pytest.raises(DeviceGone):
            c.expect("pong", timeout=2)


def test_the_devices_probe_is_the_default_for_flash_and_rtt(tmp_path):
    (tmp_path / "stations.yaml").write_text("""
lab: bench
stations:
  - id: a
    devices:
      - target: t
        serial: "77"
        probe: "0010"
        flash: { driver: probe-rs, chip: nRF52840_xxAA }
        consoles:
          log: { driver: rtt, target: nrf52840, default: true }
          trace: { driver: rtt, target: nrf52840, channel: 1 }
          other: { driver: rtt, target: nrf52840, probe: "99" }
""")
    st = Inventory.load(tmp_path).get("a")
    node = open_station(st, open_consoles=False).dut
    assert node._flash.serial == "0010"
    cons = node.consoles.drivers()
    assert [c.probe_serial for c in cons.values()] == ["0010", "0010", "99"]
    assert cons["log"].probe_owner is cons["trace"].probe_owner is not cons["other"].probe_owner
    assert [node._shares_port(c) for c in cons.values()] == [True, True, False]
    assert _signals(st)[1] == ["77", "0010"]  # both must be on USB
    assert "probe" not in station_json(st)["devices"][0]  # an older coordinator refuses it
    # a lease's holder gets the consoles without their settings, channels included
    view = _station_view(st)
    seen = Station.model_validate(consoles_back(view, consoles_apart(view)))
    assert list(seen.device().named_consoles()) == ["log", "trace", "other"]
