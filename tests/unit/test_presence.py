"""A board off the USB bus is noticed while its station is idle, not when a job finds out."""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

import pytest

from hillab.station import presence
from hillab.station.inventory import Inventory
from tests.conftest import FIXTURES, REMOTE


def _lab(tmp_path: Path, port: Path, serial: str | None = None) -> Inventory:
    lab = tmp_path / "lab"
    shutil.copytree(FIXTURES / "fake_lab", lab)
    f = lab / "stations.yaml"
    text = f.read_text()
    extra = f"port: {port}" + (f', serial: "{serial}"' if serial else "")
    text = text.replace(
        "console: { driver: fake, board: nrf-a }",
        f"console: {{ driver: fake, board: nrf-a, {extra} }}",
    )
    f.write_text(text)
    return Inventory.load(lab)


def test_a_missing_port_and_probe_are_named(tmp_path, monkeypatch, fake_dir):
    port = tmp_path / "ttyACM0"
    inv = _lab(tmp_path, port, serial="1057755079")
    st = inv.get("fake-bench/nrf-a")
    assert presence.missing(st) == [str(port)]
    port.touch()
    assert presence.missing(st) == []
    # sysfs lists the probe with the leading zeros nrfutil leaves out
    sysfs = tmp_path / "sys"
    (sysfs / "1-1.2.4.1").mkdir(parents=True)
    (sysfs / "1-1.2.4.1" / "serial").write_text("001057755079\n")
    monkeypatch.setattr(sys, "platform", "linux")
    serials = presence.usb_serials(sysfs)
    assert serials is not None and presence.missing(st, serials) == []
    assert presence.missing(st, set()) == ["probe 1057755079"]
    # a board with nothing to check isn't reported
    assert presence.missing(inv.get("fake-bench/nrf-b"), set()) == []


def test_a_board_switched_off_is_meant_to_be_off_usb(tmp_path, fake_dir):
    from hillab.station.drivers.fake import FakeBoard

    inv = _lab(tmp_path, tmp_path / "ttyACM0")
    st = inv.get("fake-bench/nrf-a")
    FakeBoard("nrf-a").reset(powered=True)
    assert presence.missing(st) == [str(tmp_path / "ttyACM0")]
    FakeBoard("nrf-a").update(powered=False)  # the teardown after a job switched it off
    assert presence.missing(st) == []


def test_a_uhubctl_port_reads_its_power_from_sysfs(tmp_path):
    from hillab.station.drivers.uhubctl import UhubctlPower

    port = tmp_path / "1-1.2:1.0" / "1-1.2-port3"
    port.mkdir(parents=True)
    settings = {"hub": "1-1.2", "port": 3}
    assert UhubctlPower.powered(settings, tmp_path) is None  # no such file: can't tell
    (port / "disable").write_text("1\n")
    assert UhubctlPower.powered(settings, tmp_path) is False
    (port / "disable").write_text("0\n")
    assert UhubctlPower.powered(settings, tmp_path) is True


def test_only_a_board_missing_past_the_grace_while_idle_is_reported(tmp_path, fake_dir):
    inv = _lab(tmp_path, tmp_path / "ttyACM0")
    sid = "fake-bench/nrf-a"
    scope = [s.qualified_id for s in inv.stations]
    assert presence.check(inv.stations, {sid}) == {}  # busy: a job resets it
    grace = presence.Grace(0.2)
    assert grace(scope, presence.check(inv.stations, set())) == {}  # just gone
    assert grace.missing(sid)
    time.sleep(0.25)
    assert list(grace(scope, presence.check(inv.stations, set()))) == [sid]
    assert grace(scope, {}) == {} and not grace.missing(sid)  # back: the grace starts again
    assert grace(scope, presence.check(inv.stations, set())) == {}


def _daemon(home, inv, board_check):
    from hillab.home import Config, HealthConfig
    from hillab.sched.daemon import Daemon

    d = Daemon(home, Config(health=HealthConfig(board_check=board_check)), inv, poll=False)
    d.start()
    return d


@pytest.mark.skipif(REMOTE, reason="the coordinator's own stations")
def test_an_idle_board_that_leaves_is_suspect_and_its_canary_returns_it(home, tmp_path, fake_dir):
    from hillab.sched import agents
    from hillab.station.drivers.fake import FakeBoard

    port = tmp_path / "ttyACM0"
    port.touch()
    inv = _lab(tmp_path, port)
    for name in ("nrf-a", "nrf-b"):
        FakeBoard(name).reset(banners={"canaries/": "canary ok"})
    sid = "fake-bench/nrf-a"
    d = _daemon(home, inv, 0)
    try:
        assert d.stations is not None
        port.unlink()  # its probe dropped off the bus while idle and powered
        agents._watch_local_boards(d)
        assert d.stations.state(sid) == "suspect"
        assert d.stations.state("fake-bench/nrf-b") == "ready"
        # its canary waits for the board: it stays suspect, never quarantined
        time.sleep(1.0)
        assert d.stations.state(sid) == "suspect"
        port.touch()  # the board is back
        agents._watch_local_boards(d)
        deadline = time.monotonic() + 20
        while d.stations.state(sid) != "ready":
            assert time.monotonic() < deadline, "the board's canary to return it"
            time.sleep(0.1)
    finally:
        d.stop()


@pytest.mark.skipif(REMOTE, reason="the coordinator's own stations")
def test_the_board_check_can_be_turned_off(home, tmp_path, fake_dir):
    from hillab.sched import agents
    from hillab.station.drivers.fake import FakeBoard

    inv = _lab(tmp_path, tmp_path / "ttyACM0")  # never there
    FakeBoard("nrf-a").reset()
    d = _daemon(home, inv, None)
    try:
        assert d.stations is not None
        agents._watch_local_boards(d)
        agents.boards_gone(d, ["fake-bench/nrf-a"], {"fake-bench/nrf-a": "a probe"})
        assert d.stations.state("fake-bench/nrf-a") == "ready"
    finally:
        d.stop()
