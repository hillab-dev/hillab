"""A device with several consoles (decision 0045)."""

from __future__ import annotations

import contextlib

import pytest

from hillab.plan.selectors import parse_selector
from hillab.remote.agent import stations_json
from hillab.remote.protocol import consoles_back
from hillab.sched.leasing import _station_view
from hillab.station import ports
from hillab.station.drivers import station_requirements
from hillab.station.drivers.base import ActionLog, Console, DeviceGone, DriverError, FlashImage
from hillab.station.handle import Node, check_power_wiring, open_station
from hillab.station.inventory import Inventory, InventoryError, Station
from hillab.station.presence import _signals

HEAD = """
lab: bench
stations:
  - id: imx
    devices:
      - target: imx95
        serial: "0010"
"""


def load(tmp_path, body: str) -> Station:
    (tmp_path / "stations.yaml").write_text(HEAD + body)
    return Inventory.load(tmp_path).get("imx")


TWO = """
        consoles:
          m7: { driver: serial, port: /dev/m7, baud: 9600 }
          linux: { driver: serial, port: /dev/linux, default: true }
"""


def test_the_default_one_is_the_devices_console(tmp_path):
    st = load(tmp_path, TWO)
    d = st.device()
    assert d.default_console is not None and d.default_console.settings == {"port": "/dev/linux"}
    assert list(d.named_consoles()) == ["linux", "m7"]  # the default first
    labels = st.device_labels(d)
    assert (labels["console"], labels["console.m7"]) == ("serial", "serial")
    assert st.matching_device(parse_selector({"console.m7": "serial"}))
    assert not st.matching_device(parse_selector({"console.m33": "serial"}))
    assert _signals(st)[0] == ["/dev/linux", "/dev/m7"]  # both must be on USB
    assert any("dut.consoles.m7" in r.by for r in station_requirements(st))


@pytest.mark.parametrize(
    ("body", "why"),
    [
        (TWO + "        console: { driver: fake }\n", "both `console` and `consoles`"),
        ("        consoles: {}\n", "empty"),
        ("        consoles: { a: { driver: fake }, b: { driver: fake } }\n", "none of a, b"),
        (
            "        consoles: { a: { driver: fake, default: true }, "
            "b: { driver: fake, default: true } }\n",
            "a and b of a, b",
        ),
        ("        consoles: { M7/x: { driver: fake, default: true } }\n", "console name 'M7/x'"),
        ("        consoles: { a: { driver: none, default: true } }\n", "driver `none`"),
        (
            "        consoles: { a: { driver: rtt, target: t, default: true }, "
            'b: { driver: rtt, target: t, probe: "10" } }\n',
            "'a' and 'b' use the same debug probe and channel",
        ),
        (
            "        consoles: { a: { driver: rtt, target: t, default: true }, "
            "b: { driver: rtt, target: u, channel: 1 } }\n",
            "need the same `target` and `frequency`",
        ),
        (
            "        consoles: { a: { driver: serial, port: /dev/x, default: true }, "
            "b: { driver: serial, port: /dev/x } }\n",
            "'a' and 'b' use the same port",
        ),
        ("        consoles: { a: { driver: serial, default: true } }\n", "dut.consoles.a"),
    ],
)
def test_what_an_inventory_cannot_say(tmp_path, body, why):
    with pytest.raises(InventoryError) as e:
        load(tmp_path, body)
    assert why in str(e.value)


def test_what_others_are_told(tmp_path):
    st = load(tmp_path, TWO)
    # a lease's holder: the drivers' names, no settings
    [dev] = _station_view(st)["devices"]
    assert dev["consoles"] == {
        "m7": {"driver": "serial", "default": False},
        "linux": {"driver": "serial", "default": True},
    }
    assert Station.model_validate({k: v for k, v in _station_view(st).items() if k != "lab"})


def test_an_earlier_release_sees_the_default_console(tmp_path):
    """It refuses a key it doesn't know in a device, and with it all of the agent's stations."""
    st = load(tmp_path, TWO.replace("default: true", "default: true, board_powered: false"))
    sent = stations_json([st])
    [dev] = sent["stations"][0]["devices"]
    assert "consoles" not in dev and dev["console"] == {"driver": "serial", "port": "/dev/linux"}
    back = consoles_back(sent["stations"][0], sent["consoles"]["bench/imx"])
    assert Station.model_validate({k: v for k, v in back.items() if k != "lab"}).devices == (
        st.devices
    )
    one = load(tmp_path, "        console: { driver: fake }\n")
    assert set(stations_json([one])) == {"stations"}
    assert "consoles" not in stations_json([one])["stations"][0]["devices"][0]


FAKES = """
        flash: { driver: fake, board: a }
        power: { driver: fake, board: a }
        consoles:
          m7: { driver: fake, board: m7 }
          linux: { driver: fake, board: a, default: true }
"""


@pytest.fixture
def fakes(tmp_path, fake_dir):
    from hillab.station.drivers.fake import FakeBoard

    FakeBoard("a").reset(responses={"who": "linux here"})
    FakeBoard("m7").reset(responses={"who": "m7 here"})
    return load(tmp_path, FAKES)


def test_each_has_its_own_output_and_log(fakes, tmp_path):
    with contextlib.closing(open_station(fakes, attachments=tmp_path / "att")) as h:
        assert [c.is_open for c in h.dut.consoles.drivers().values()] == [True, True]
        assert list(h.dut.consoles) == ["linux", "m7"] and len(h.dut.consoles) == 2
        assert h.dut.consoles["linux"] is h.dut.console and "m33" not in h.dut.consoles
        for name, con in h.dut.consoles.items():
            con.send("who\n")
            con.expect(f"{name} here", timeout=5)
        with pytest.raises(DriverError, match=r"no console 'm33' \(it has: linux, m7\)") as e:
            h.dut.consoles["m33"]
        assert e.value.code == "no_console"
    assert "linux here" in (tmp_path / "att" / "console-dut.log").read_text()
    log = (tmp_path / "att" / "console-dut.m7.log").read_text()
    assert "m7 here" in log and "linux" not in log


def test_a_lone_console_has_a_name_too(fake_lab):
    with contextlib.closing(open_station(fake_lab.get("nrf-a"))) as h:
        assert list(h.dut.consoles) == ["console"]
        assert h.dut.consoles["console"] is h.dut.console


# ---------------------------------------------------------------- power and flashing
class Port(Console):
    """A console on a port that goes away with the board's power, unless it has its own."""

    def __init__(self, port: str, events: list[str], resume_fails: bool = False):
        super().__init__()
        self.port, self.events, self.resume_fails = port, events, resume_fails
        self._serial: object | None = None

    def _open(self):
        self._serial = object()

    def pause(self):
        self._serial = None
        self.events.append(f"pause {self.port}")

    def resume(self):
        self.events.append(f"resume {self.port}")
        if self.resume_fails:
            raise DeviceGone(f"{self.port} gone")
        self._serial = object()


class Flash:
    name = "flash"

    def __init__(self, port: str, events: list[str]):
        self.port, self.events = port, events

    def flash(self, image):
        self.events.append("flash")

    def reset(self):
        self.events.append("reset")


class Power:
    name = "switch"
    off_time = 0

    def __init__(self, events: list[str]):
        self.events, self.is_on = events, True

    def on(self):
        self.events.append("on")
        self.is_on = True

    def off(self):
        self.events.append("off")
        self.is_on = False

    def cycle(self):
        self.off()
        self.on()


@pytest.fixture
def board(monkeypatch):
    """Two consoles on the board's USB, and one on an adapter with its own supply."""
    events: list[str] = []
    power = Power(events)
    cons = {n: Port(f"/dev/{n}", events) for n in ("linux", "m7", "own")}
    monkeypatch.setattr(ports, "present", lambda p: power.is_on or p == "/dev/own")
    monkeypatch.setattr(ports, "same", lambda a, b: a == b)
    monkeypatch.setattr(ports, "usb_identity", lambda p: None)
    others = {n: c for n, c in cons.items() if n != "linux"}
    flash = Flash("/dev/m7", events)
    node = Node(
        "dut", None, {}, power, flash, cons["linux"], ActionLog(),
        consoles=others, console_name="linux", own_supply=["own"], port_timeout_s=1,
    )  # fmt: skip
    for c in cons.values():
        c.open()
    return node, cons, events


def test_a_power_cycle_lets_go_of_every_port_the_board_powers(board):
    node, _, events = board
    node.power.cycle()
    assert events == [
        "pause /dev/linux", "pause /dev/m7", "off", "on", "resume /dev/linux", "resume /dev/m7",
    ]  # fmt: skip


def test_a_flash_borrows_only_the_port_it_shares(board):
    node, cons, events = board
    for c in cons.values():
        c._feed(b"old banner\n")
    node.flash(FlashImage(artifact=None, files={}))
    assert events == ["pause /dev/m7", "flash", "resume /dev/m7"]
    for c in cons.values():  # output from before the flash doesn't count on any of them
        c._feed(b"new\n")
        assert c.expect("banner|new", timeout=1)[0] == "new"


def test_a_reset_borrows_it_too(board):
    """An nRF52840 DK with its RTT console open: `probe-rs reset` found the J-Link busy."""
    node, _, events = board
    node.reset()
    assert events == ["pause /dev/m7", "reset", "resume /dev/m7"]


def test_one_that_does_not_come_back_leaves_the_others_reading(board, monkeypatch):
    node, cons, events = board
    monkeypatch.setattr(ports, "same", lambda a, b: True)  # all share the flash tool's port
    cons["linux"].resume_fails = True
    with pytest.raises(DeviceGone, match="/dev/linux gone"):
        node.flash(FlashImage(artifact=None, files={}))
    assert events[-3:] == ["resume /dev/linux", "resume /dev/m7", "resume /dev/own"]


def test_the_wiring_check_does_not_judge_by_an_adapter_with_its_own_supply(board):
    node, _, _ = board
    node._console_name, node._own_supply = "linux", frozenset({"linux", "own"})
    assert check_power_wiring(node) == (
        True,
        "switch switches this board (console port went away and came back)",
    )
