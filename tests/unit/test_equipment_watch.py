"""Equipment seen to go and come back (issue #67): hubs on a Mac, from ``ioreg``, and pieces
asked over the network, looked at in the background."""

from __future__ import annotations

import plistlib
import threading
import time
from pathlib import Path

import pytest

from hillab.sched.agents import _equipment
from hillab.sched.equipment import EquipmentBook, lab_pieces
from hillab.station import equipment
from hillab.station.drivers import uhubctl
from hillab.station.drivers.uhubctl import UhubctlPower, parse_ioreg
from hillab.station.equipment import MISSES, Piece, Watch

# a bench Mac with two hubs, one behind the other, and a board (macOS 13)
RECORDED = Path(__file__).parents[1] / "data" / "ioreg-hubs.plist"


@pytest.fixture
def mac(monkeypatch):
    """This host is a Mac; returns what its USB tree lists, to change."""
    listed = parse_ioreg(RECORDED.read_bytes())
    monkeypatch.setattr(uhubctl.sys, "platform", "darwin")
    monkeypatch.setattr(uhubctl, "SYSFS_USB", "/nowhere")
    monkeypatch.setattr(uhubctl, "mac_usb", lambda: listed)
    return listed


def _seen(piece: str) -> str | None:
    return UhubctlPower.equipment_seen(piece, sysfs_root="/nowhere")


def test_ioreg_names_hubs_as_uhubctl_does():
    listed = parse_ioreg(RECORDED.read_bytes())
    assert set(listed) == {"0-1", "0-1.3", "20-1", "20-1.3", "20-1.3.3"}
    assert len(set(listed.values())) == 5  # a session each
    assert parse_ioreg(plistlib.dumps([{"locationID": 0x01A00000, "sessionID": 7}])) == {
        "1-10": "7"
    }


def test_a_hub_on_a_mac_goes_and_comes_back(mac):
    first = _seen("hub:20-1.3")
    assert first and _seen("hub-port:20-1.3#3") == first
    mac["20-1.3"] = "99"  # replugged: a new session
    assert _seen("hub:20-1.3") == "99"
    del mac["20-1.3"]
    assert _seen("hub:20-1.3") is None and _seen("hub-port:20-1.3#3") is None


def test_a_mac_whose_usb_cant_be_read_says_nothing(monkeypatch, mac):
    monkeypatch.setattr(uhubctl, "mac_usb", lambda: None)
    assert _seen("hub:20-1.3") == ""
    power = UhubctlPower("20-1.3", 3, sysfs_root="/nowhere")
    assert power._gone_hub() is None


def test_a_fault_on_a_mac_names_the_hub_that_went(mac):
    power = UhubctlPower("20-1.3", 3, sysfs_root="/nowhere")
    assert power._gone_hub() is None
    del mac["20-1.3"]
    assert power._gone_hub() == "hub:20-1.3"
    del mac["20-1"]
    assert power._gone_hub() == "hub:20-1"


def test_ioreg_that_fails_is_no_hub_gone(monkeypatch):
    def fails(*a, **k):
        raise OSError("no ioreg")

    monkeypatch.setattr(uhubctl, "_mac_last", (0.0, None))
    monkeypatch.setattr(uhubctl.subprocess, "run", fails)
    assert uhubctl.mac_usb() is None


# ------------------------------------------------------------------------------- the watch
PLUG = Piece("plug:10.0.0.5", "plug", "10.0.0.5", stations=["l/a"])
HUB = Piece("hub:1-1", "hub", "1-1", stations=["l/a"])


class Looks:
    """A ``Watch`` with its own clock, and answers to give."""

    def __init__(self, monkeypatch):
        self.now, self.answers, self.asked = 1000.0, {PLUG.id: "b1", HUB.id: "1-2"}, 0
        monkeypatch.setattr(equipment, "seen", self._seen)
        self.watch = Watch(clock=lambda: self.now)

    def _seen(self, stations, pieces):
        self.asked += any(p.id == PLUG.id for p in pieces)
        return {p.id: self.answers[p.id] for p in pieces if self.answers[p.id] != ""}

    def report(self, after: float = 0.0) -> dict:
        self.now += after
        self.watch.report([], [PLUG, HUB])
        end = time.monotonic() + 5
        while any(look.running for look in self.watch._looks.values()):
            assert time.monotonic() < end
            time.sleep(0.005)
        return {p["id"]: p for p in self.watch.report([], [PLUG, HUB])}


def test_a_plug_has_gone_after_two_misses_in_a_row(monkeypatch):
    looks = Looks(monkeypatch)
    assert looks.report()[PLUG.id]["seen"] == "b1"
    looks.answers[PLUG.id] = None
    assert looks.report(16)[PLUG.id]["seen"] == "b1"  # one miss: Wi-Fi does that
    gone = looks.report(6)[PLUG.id]
    assert gone["seen"] is None and gone["unseen_s"] == 22.0  # last found 22 s before
    assert looks.report(6)[PLUG.id] == gone  # the same report, until something changes
    looks.answers[PLUG.id] = "b2"
    back = looks.report(6)[PLUG.id]
    assert back["seen"] == "b2" and "unseen_s" not in back
    assert MISSES == 2


def test_misses_must_be_in_a_row_and_cant_tell_is_no_miss(monkeypatch):
    looks = Looks(monkeypatch)
    looks.report()
    for answer in (None, "b1", None, "b1", "", ""):
        looks.answers[PLUG.id] = answer
        assert looks.report(16)[PLUG.id]["seen"] == "b1"


def test_a_plug_is_asked_now_and_then_and_a_hub_every_time(monkeypatch):
    looks = Looks(monkeypatch)
    looks.report()
    looks.answers[HUB.id] = None
    assert looks.report(1)[HUB.id]["seen"] is None
    assert looks.asked == 1
    looks.report(15)
    assert looks.asked == 2


def test_a_plug_that_hangs_doesnt_hold_up_the_report(monkeypatch):
    release = threading.Event()

    def slow(stations, pieces):
        if pieces and pieces[0].id == PLUG.id:
            release.wait(10)
        return {}

    monkeypatch.setattr(equipment, "seen", slow)
    watch = Watch()
    t0 = time.monotonic()
    for _ in range(3):
        assert "seen" not in {p["id"]: p for p in watch.report([], [PLUG, HUB])}[PLUG.id]
    assert time.monotonic() - t0 < 5
    assert sum(t.name == f"look {PLUG.id}" for t in threading.enumerate()) == 1
    release.set()


# ----------------------------------------------------------------- what the coordinator does
def _report(seen: str | None, **more) -> list[dict]:
    own = [{**PLUG.as_json(), "seen": seen, **more}]
    return lab_pieces({"bee": _equipment(own, {"l/a"})})


def test_a_plug_goes_twice_is_quarantined_and_comes_back(tmp_path):
    pid = "bee/plug:10.0.0.5"
    book = EquipmentBook(lambda: _report("b1"), tmp_path)
    book.observe(_report("b1"))
    # the board behind it failed 20 s before the plug was missed: the plug's doing
    book.station_fault("l/a", "console_silent", "job", 0.0, 1)
    book._station_faults[0].at -= 20
    since = time.monotonic()
    book.observe(_report(None, unseen_s=22.0))
    assert book.state(pid).state == "suspect"
    assert [e["code"] for e in book.events(pid) if e["kind"] == "fault"] == ["equipment_gone"]
    assert [f.sid for _, f in book.claim_gone(since)] == ["l/a"]
    assert book.observe(_report("b2")) == []  # suspect holds nothing: nothing to return
    book.observe(_report(None))
    assert book.state(pid).state == "quarantined" and book.held("l/a")
    assert book.observe(_report("b3")) == [pid]


def test_a_plug_power_cycled_between_two_looks_comes_back(tmp_path):
    pid = "bee/plug:10.0.0.5"
    book = EquipmentBook(lambda: _report("b1"), tmp_path)
    book.observe(_report("b1"))
    for _ in range(2):
        book.fault(pid, "plug_unreachable", "l/a", None)
    assert book.observe(_report("b1")) == []
    assert book.observe(_report("b2")) == [pid]


def test_a_fault_long_before_the_plug_went_stays_the_stations(tmp_path):
    book = EquipmentBook(lambda: _report("b1"), tmp_path)
    book.observe(_report("b1"))
    book.station_fault("l/a", "flash_failed", "job", 0.0, 1)
    book._station_faults[0].at -= 20
    since = time.monotonic()
    book.observe(_report(None))  # an older agent: it doesn't say how long
    assert book.claim_gone(since) == []
