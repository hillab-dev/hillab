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


def test_a_missing_port_and_probe_are_named(tmp_path, monkeypatch):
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


def test_only_a_board_missing_past_the_grace_while_idle_is_reported(tmp_path):
    inv = _lab(tmp_path, tmp_path / "ttyACM0")
    sid = "fake-bench/nrf-a"
    a = presence.Absence(grace_s=0.2)
    assert a.check(inv.stations, set()) == {}  # just gone: a probe re-enumerating
    time.sleep(0.25)
    assert a.check(inv.stations, {sid}) == {}  # busy: a job resets it
    assert a.check(inv.stations, set()) == {}  # the grace starts again
    time.sleep(0.25)
    assert list(a.check(inv.stations, set())) == [sid]
    (tmp_path / "ttyACM0").touch()
    assert a.check(inv.stations, set()) == {}


@pytest.mark.skipif(REMOTE, reason="the coordinator's own stations")
def test_an_idle_board_that_leaves_is_suspect_and_its_canary_returns_it(home, tmp_path, fake_dir):
    from hillab.home import Config
    from hillab.sched import agents
    from hillab.sched.daemon import Daemon
    from hillab.station.drivers.fake import FakeBoard

    port = tmp_path / "ttyACM0"
    port.touch()
    inv = _lab(tmp_path, port)
    for name in ("nrf-a", "nrf-b"):
        FakeBoard(name).reset(banners={"canaries/": "canary ok"})
    sid = "fake-bench/nrf-a"
    d = Daemon(home, Config(), inv, poll=False)
    d.start()
    try:
        assert d.stations is not None
        agents._local_absence[id(d)] = presence.Absence(grace_s=0.0)
        port.unlink()  # its probe dropped off the bus while idle
        agents._watch_local_boards(d)
        assert d.stations.state(sid) == "suspect"
        assert d.stations.state("fake-bench/nrf-b") == "ready"
        # its canary finds no board: no verdict, it stays suspect (never quarantined)
        time.sleep(1.0)
        assert d.stations.state(sid) == "suspect"
        assert d.health is not None
        d.health._link_wait.pop(sid, None)  # don't wait out the retry
        port.touch()  # the board is back
        deadline = time.monotonic() + 20
        while d.stations.state(sid) != "ready":
            assert time.monotonic() < deadline, "the board's canary to return it"
            time.sleep(0.1)
    finally:
        d.stop()
