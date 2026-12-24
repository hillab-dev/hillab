from __future__ import annotations

import os
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from hillab.cli.init import render_stations
from hillab.station.detect import detect, parse_uhubctl, udev_rule
from hillab.station.inventory import Inventory

UHUBCTL = """\
Current status for hub 2-2 [2109:0817 VIA Labs, Inc. USB3.0 Hub, USB 3.10, 4 ports, ppps]
  Port 1: 00a0 off
Current status for hub 1-1.2.4 [2109:2817 VIA Labs, Inc. USB2.0 Hub, USB 2.10, 4 ports, ppps]
  Port 2: 0103 power enable connect [10c4:ea60]
  Port 3: 0503 power highspeed enable connect [1366:1024 SEGGER J-Link 000683612121]
Current status for hub 1-1.2 [2109:2817 VIA Labs, Inc. USB2.0 Hub, USB 2.10, 4 ports, ppps]
  Port 1: 0000 off
  Port 2: 0103 power enable connect [10c4:ea60]
"""


def fake_board(
    root: Path,
    by_id: str,
    tty: str,
    usb_path: str,
    vendor: str,
    serial: str | None,
    product: str | None = None,
):
    """/dev/serial/by-id/<by_id> -> ttyX, and /sys/class/tty/ttyX/device inside the USB device."""
    dev = root / "dev"
    (dev / "serial" / "by-id").mkdir(parents=True, exist_ok=True)
    (dev / tty).touch()
    os.symlink(dev / tty, dev / "serial" / "by-id" / by_id)
    usb = root / "sys" / "devices" / "usb1" / usb_path
    iface = usb / f"{usb_path}:1.0" / tty
    iface.mkdir(parents=True)
    (usb / "idVendor").write_text(vendor + "\n")
    if product:
        (usb / "idProduct").write_text(product + "\n")
    (usb / "product").write_text("probe\n")
    if serial:
        (usb / "serial").write_text(serial + "\n")
    (root / "sys" / "class" / "tty" / tty).mkdir(parents=True)
    os.symlink(iface, root / "sys" / "class" / "tty" / tty / "device")


def bench(tmp_path: Path):
    fake_board(
        tmp_path,
        "usb-SEGGER_J-Link_000683612121-if00",
        "ttyACM0",
        "1-1.2.4.3",
        "1366",
        "000683612121",
    )
    fake_board(
        tmp_path, "usb-Silicon_Labs_CP2102N_aa-if00-port0", "ttyUSB0", "1-1.2.2", "10c4", "aa"
    )
    fake_board(
        tmp_path, "usb-SEGGER_J-Link_000683930094-if00", "ttyACM1", "1-3", "1366", "000683930094"
    )
    return detect(tmp_path / "dev" / "serial" / "by-id", tmp_path / "sys", uhubctl_output=UHUBCTL)


def test_parse_uhubctl_keeps_switchable_hubs_and_off_ports():
    hubs, off = parse_uhubctl(UHUBCTL)
    assert hubs == {"2-2": "2109:0817", "1-1.2.4": "2109:2817", "1-1.2": "2109:2817"}
    assert ("1-1.2", "1") in off


@pytest.mark.posix_only
def test_detect_traces_ports_to_probes_and_hub_ports(tmp_path):
    det = bench(tmp_path)
    by_serial = {p.serial: p for p in det.ports}
    nrf = by_serial["000683612121"]
    assert (nrf.family, nrf.hub, nrf.hub_port) == ("nrf", "1-1.2.4", "3")
    assert by_serial["aa"].family == "esp32"
    assert det.ports_off == [("1-1.2", "1")]  # USB 3 halves are left out


@pytest.mark.posix_only
def test_init_inventory_from_detected_boards_loads(tmp_path):
    det = bench(tmp_path)
    for p in det.ports:  # what J-Link's tool calls the one on a DK
        p.probe = "J-Link OB-SAM3U128-V2-NordicSemi" if p.family == "nrf" else None
    text, msgs = render_stations("nrf52840dk/nrf52840", det)
    inv_file = tmp_path / "lab" / "stations.yaml"
    inv_file.parent.mkdir()
    inv_file.write_text(text)
    inv = Inventory.load(inv_file.parent)
    a, b = inv.stations
    assert a.device().serial == "000683612121"
    assert a.device().power.settings == {"hub": "1-1.2.4", "port": 3}
    assert b.device().power.driver == "none"  # on a port nothing can switch
    assert len(msgs) == 3 and "which model" in msgs[2]

    text, _ = render_stations("esp32c3_devkitc/esp32c3", det)
    esp = YAML(typ="safe").load(text)["stations"][0]["devices"][0]
    assert esp["flash"] == {"driver": "esptool", "port": det.ports[2].by_id, "chip": "esp32c3"}
    assert esp["console"]["dtr"] is False and esp["console"]["rts"] is False


def test_init_template_when_nothing_is_connected():
    text, msgs = render_stations("nrf52840dk/nrf52840", None, sysfs=True)
    assert "/dev/serial/by-id/CHANGE-ME" in text and msgs == []


def test_init_template_where_there_is_no_sysfs_names_ports_by_usb_serial():
    """Found walking the quickstart as a new macOS user: the template named Linux's
    /dev/serial/by-id, which a Mac doesn't have, and didn't say detection never ran."""
    text, [msg] = render_stations("esp32s3_devkitc/esp32s3/procpu", None, sysfs=False)
    assert "port: usb:CHANGE-ME" in text and "by-id" not in text
    assert "usb:<the board's USB serial number>" in msg


def test_udev_rule_names_the_hub():
    rule = udev_rule({"1-1.2": "2109:2817", "2-2": "2109:0817"})
    assert 'ATTRS{idVendor}=="2109", ATTRS{idProduct}=="0817|2817"' in rule
    assert "*-port*/disable" in rule


@pytest.mark.posix_only
def test_ports_switched_off_in_sysfs_without_uhubctl(tmp_path):
    """HIL Lab keeps a port off through its sysfs 'disable' file, readable by anyone: init
    reports it even where uhubctl can't list the hub (not installed, or no permission)."""
    port = tmp_path / "sys" / "bus" / "usb" / "devices" / "1-1.2.4:1.0" / "1-1.2.4-port3"
    port.mkdir(parents=True)
    (port / "disable").write_text("1\n")
    on = port.parent / "1-1.2.4-port1"
    on.mkdir()
    (on / "disable").write_text("0\n")
    (tmp_path / "dev" / "serial" / "by-id").mkdir(parents=True)
    det = detect(tmp_path / "dev" / "serial" / "by-id", tmp_path / "sys", uhubctl_output="")
    assert det.ports_off == [("1-1.2.4", "3")]


@pytest.mark.posix_only  # detect() reads sysfs
def test_no_board_found_says_what_to_check(tmp_path):
    (tmp_path / "by-id").mkdir()
    det = detect(tmp_path / "by-id", tmp_path / "sys", uhubctl_output="")
    _, [msg] = render_stations("nrf52840dk/nrf52840", det, sysfs=True)
    assert "nrfutil device list" in msg and "hillab init --force" in msg
    _, [msg] = render_stations("esp32c3_devkitc/esp32c3", det, sysfs=True)
    assert "/dev/serial/by-id/" in msg


def test_a_template_left_unfilled_is_the_inventorys_fault_not_the_boards(tmp_path):
    """Found walking the quickstart: `hillab run` before filling in `init`'s template tried
    the board three times as `device_gone` and raised its fault rate. It is `bad_config`: the
    test's setup, not retried, and nothing to tear down."""
    from hillab.sched.executor import station_teardown
    from hillab.station.drivers.base import DriverError
    from hillab.station.handle import open_station, placeholders
    from hillab.testkit.diagnosers import diagnose_exception

    text, _ = render_stations("nrf52840dk/nrf52840", None)
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "stations.yaml").write_text(text)
    (st,) = Inventory.load(tmp_path / "lab").stations
    assert placeholders(st)  # the probe's serial and the console port, at least
    with pytest.raises(DriverError) as e:
        open_station(st)
    assert e.value.code == "bad_config" and "CHANGE-ME" in str(e.value)
    assert diagnose_exception(e.value, "open", "setup", False).kind == "test"
    ok, _msg, code, _equipment = station_teardown(st, None)
    assert ok and code is None


class ProbePower:
    """A driver from a package: it knows its own probe by vendor and product."""

    slot = "power"
    name = "probepower"
    usb_ids = (("CAFE", "0x00Ab", "acme"), ("cafe", None, None), ("bad", None, None))

    def on(self) -> None: ...
    def off(self) -> None: ...
    def cycle(self) -> None: ...


@pytest.fixture
def probe_driver(monkeypatch):
    from importlib.metadata import EntryPoint, entry_points

    from hillab.station.drivers import registry

    eps = [
        *entry_points(group=registry.GROUP),
        EntryPoint("power.probepower", f"{__name__}:ProbePower", registry.GROUP),
    ]
    monkeypatch.setattr(registry, "entry_points", lambda group: eps)
    registry.reset()
    yield
    registry.reset()


def test_the_built_in_drivers_recognize_the_boards_they_flash():
    from hillab.station.drivers.registry import usb_ids

    by_vendor = {(i.vendor, i.product): (i.family, i.driver) for i in usb_ids()}
    assert by_vendor[("1366", None)] == ("nrf", "flash.west")
    for vendor in ("10c4", "1a86", "303a"):
        assert by_vendor[(vendor, None)] == ("esp32", "flash.esptool")


@pytest.mark.posix_only
def test_an_installed_driver_adds_the_devices_detect_and_the_udev_rule_know(tmp_path, probe_driver):
    fake_board(tmp_path, "usb-Acme_probe_p1-if00", "ttyACM0", "1-4", "cafe", "p1", "00ab")
    fake_board(tmp_path, "usb-Acme_other_p2-if00", "ttyACM1", "1-5", "cafe", "p2", "0001")
    det = detect(tmp_path / "dev" / "serial" / "by-id", tmp_path / "sys", uhubctl_output="")
    by_serial = {p.serial: p for p in det.ports}
    assert (by_serial["p1"].family, by_serial["p1"].driver) == ("acme", "power.probepower")
    # any other product of the vendor: recognized, with no family
    assert (by_serial["p2"].family, by_serial["p2"].driver) == (None, "power.probepower")

    rule = udev_rule({"1-1.2": "2109:2817"})
    assert 'ATTR{idVendor}=="cafe", ATTR{idProduct}=="00ab", MODE="0660", GROUP="dialout"' in rule
    assert "# for power.probepower" in rule
    # a whole vendor gets no rule, and the built-in drivers name none by product
    assert rule.count("cafe") == 1 and "1366" not in rule


def test_the_udev_rule_without_driver_devices_is_the_hubs_alone():
    rule = udev_rule({"1-1.2": "2109:2817"}, usb_ids=[])
    assert len(rule.splitlines()) == 3


def _port(device, serial, location, vid, pid, product=None):
    from hillab.station.ports import PortInfo

    return PortInfo(device, serial, location, None, vid, pid, product)


# What pyserial lists on a Mac and a Windows bench host (serial numbers made up)
MAC = [
    _port("/dev/cu.BLTH", None, None, None, None),
    _port(
        "/dev/cu.usbserial-141330",
        "08bd0000aaaa",
        "20-1.3.3",
        0x10C4,
        0xEA60,
        "CP2102N USB to UART Bridge Controller",
    ),
    _port("/dev/cu.usbmodem0010500000011", "001050000001", "20-1.2", 0x1366, 0x1024, "J-Link"),
]
MAC_UHUBCTL = """\
Current status for hub 20-1.3 [2109:2817 VIA Labs, Inc. USB2.0 Hub, USB 2.10, 4 ports, ppps]
  Port 1: 0000 off
  Port 3: 0000 off
Current status for hub 0-1.3 [2109:0817 VIA Labs, Inc. USB3.0 Hub, USB 3.10, 4 ports, ppps]
  Port 3: 00a0 off
"""
WINDOWS = [
    _port("COM3", "001057000005", "1-1:x.2", 0x1366, 0x1069),
    _port("COM4", "001057000005", "1-1:x.0", 0x1366, 0x1069),
    _port("COM5", "D25700000000", "1-7:x.0", 0x10C4, 0xEA60),
]


def _device(tmp_path, board, det, sysfs=False):
    """The one station ``init`` writes for ``board``, read back as an inventory."""
    text, msgs = render_stations(board, det, sysfs=sysfs)
    lab = tmp_path / "lab"
    lab.mkdir(exist_ok=True)
    (lab / "stations.yaml").write_text(text, encoding="utf-8")
    (st,) = Inventory.load(lab).stations
    return st.device(), text, msgs


@pytest.fixture
def on_a_mac(monkeypatch):
    from hillab.util import hostos

    monkeypatch.setattr(hostos, "WINDOWS", False)


def test_init_on_a_mac_finds_boards_and_their_hub_ports(tmp_path, on_a_mac):
    from hillab.station.detect import detect_listed

    det = detect_listed(MAC, uhubctl_output=MAC_UHUBCTL)
    assert len(det.ports) == 2  # not Bluetooth
    # the board's own port is off, and still listed there; USB 3 halves are left out
    assert det.ports_off == [("20-1.3", "1")]
    esp, text, [msg] = _device(tmp_path, "esp32s3_devkitc/esp32s3/procpu", det)
    assert esp.console.settings["port"] == esp.flash.settings["port"] == "usb:08bd0000aaaa"
    assert esp.power.settings == {"hub": "20-1.3", "port": 3}
    assert "hub 20-1.3 port 3" in msg and "CHANGE-ME" not in text
    nrf, _, _ = _device(tmp_path, "nrf52840dk/nrf52840", det)
    assert nrf.serial == "001050000001" and nrf.power.driver == "none"


def test_init_on_a_mac_without_uhubctl_says_how_to_get_it(monkeypatch, on_a_mac):
    from hillab.station import detect as module

    monkeypatch.setattr(module, "_run_uhubctl", lambda: None)
    [note] = module.detect_listed(MAC).notes
    assert "brew install uhubctl" in note and "apt" not in note


def test_init_on_windows_finds_boards_and_never_asks_uhubctl(tmp_path, monkeypatch):
    from hillab.station import detect as module
    from hillab.util import hostos

    monkeypatch.setattr(hostos, "WINDOWS", True)
    monkeypatch.setattr(module, "_run_uhubctl", lambda: pytest.fail("no uhubctl on Windows"))
    det = module.detect_listed(WINDOWS)
    assert det.notes == [] and len(det.ports) == 2
    esp, _, _ = _device(tmp_path, "esp32c6_devkitc/esp32c6/hpcore", det)
    assert esp.console.settings["port"] == "usb:D25700000000" and esp.power.driver == "none"
    # one board, two ports: one station, on the port this board's console uses, saying where
    # else to look
    nrf, text, msgs = _device(tmp_path, "nrf54l15dk/nrf54l15/cpuapp", det)
    assert nrf.console.settings["port"] == "usb:001057000005#1"
    assert "try usb:001057000005#0" in text and "2 serial ports" in msgs[1]


@pytest.mark.parametrize("serials", [("0001", "0001"), (None, None), ("a b", "a#b")])
def test_a_serial_number_that_cant_name_one_board_isnt_used(tmp_path, on_a_mac, serials):
    from hillab.station.detect import detect_listed

    listed = [
        _port(f"/dev/cu.usbserial-{i}", s, f"20-{i}", 0x10C4, 0xEA60)
        for i, s in enumerate(serials, 1)
    ]
    det = detect_listed(listed, uhubctl_output="")
    assert [p.by_id for p in det.ports] == ["/dev/cu.usbserial-1", "/dev/cu.usbserial-2"]
    assert len(det.notes) == 2 and "can change" in det.notes[0]
    text, _ = render_stations("esp32_devkitc/esp32/procpu", det, sysfs=False)
    assert len(YAML(typ="safe").load(text)["stations"]) == 2


def test_nothing_found_without_sysfs_names_a_command_that_works_there(on_a_mac):
    from hillab.station.detect import detect_listed

    det = detect_listed([], uhubctl_output="")
    text, msgs = render_stations("esp32c3_devkitc/esp32c3", det, sysfs=False)
    said = " ".join(msgs)
    assert "usb:CHANGE-ME" in text and "by-id" not in said + text and "pyserial-ports -v" in said


@pytest.mark.posix_only
def test_a_board_with_two_ports_is_one_station_on_linux(tmp_path):
    fake_board(tmp_path, "usb-SEGGER_J-Link_1-if00", "ttyACM0", "1-2", "1366", "1")
    usb = tmp_path / "sys" / "devices" / "usb1" / "1-2" / "1-2:1.2" / "ttyACM1"
    usb.mkdir(parents=True)
    (tmp_path / "dev" / "ttyACM1").touch()
    by_id = tmp_path / "dev" / "serial" / "by-id"
    os.symlink(tmp_path / "dev" / "ttyACM1", by_id / "usb-SEGGER_J-Link_1-if02")
    (tmp_path / "sys" / "class" / "tty" / "ttyACM1").mkdir()
    os.symlink(usb, tmp_path / "sys" / "class" / "tty" / "ttyACM1" / "device")
    det = detect(by_id, tmp_path / "sys", uhubctl_output="")
    dut, text, _ = _device(tmp_path, "nrf5340dk/nrf5340/cpuapp", det, sysfs=True)
    assert dut.console.settings["port"].endswith("if00") and "if02" in text


JLINKS = """\
J-Link>ShowEmuList USB
J-Link[0]: Connection: USB, Serial number: 1064000001, ProductName: J-Link MCU-Link, Nickname: <not set>
J-Link[1]: Connection: USB, Serial number: 960000002, ProductName: J-Link OB-K22-NordicSemi, Nickname: <not set>
J-Link[2]: Connection: USB, Serial number: 50000003, ProductName: J-Link EDU Mini, Nickname: <not set>
"""
MCULINK = _port("/dev/cu.usbmodem1", "001064000001", "20-1", 0x1366, 0x1024, "J-Link")
NORDIC = _port("/dev/cu.usbmodem2", "000960000002", "20-2", 0x1366, 0x1055, "J-Link")
EDU = _port("/dev/cu.usbmodem3", "000050000003", "20-3", 0x1366, 0x0101, "J-Link")
EDU2 = _port("/dev/cu.usbmodem4", "000050000004", "20-4", 0x1366, 0x0101, "J-Link")


def _jlinks(*listed, names=JLINKS):
    from hillab.station.detect import detect_listed, name_jlinks

    det = detect_listed(list(listed), uhubctl_output="")
    name_jlinks(det, names)
    return det


def _serials(text):
    stations = YAML(typ="safe").load(text)["stations"]
    return [s["devices"][0]["serial"] for s in stations]


def test_init_leaves_out_a_jlink_on_another_makers_board(on_a_mac):
    """Found with an FRDM-RW612 beside an nRF9160 DK: both became nRF9160 DKs."""
    text, msgs = render_stations("nrf9160dk/nrf9160", _jlinks(MCULINK, NORDIC), sysfs=False)
    assert _serials(text) == ["000960000002"]
    assert any("left out 001064000001 (J-Link MCU-Link)" in m for m in msgs)
    # on its own it isn't taken for a Nordic board either
    text, msgs = render_stations("nrf9160dk/nrf9160", _jlinks(MCULINK), sysfs=False)
    assert _serials(text) == ["CHANGE-ME"] and "--serial 001064000001" in " ".join(msgs)


def test_init_asks_which_jlink_when_it_cant_tell(on_a_mac):
    board = "nrf9160dk/nrf9160"
    text, msgs = render_stations(board, _jlinks(EDU), sysfs=False)
    assert _serials(text) == ["000050000003"]  # the only one: as good as said
    text, msgs = render_stations(board, _jlinks(EDU, EDU2), sysfs=False)
    assert _serials(text) == ["CHANGE-ME"]
    assert any("can't tell" in m and "000050000003" in m and "000050000004" in m for m in msgs)
    text, msgs = render_stations(board, _jlinks(EDU, NORDIC), sysfs=False)
    assert _serials(text) == ["000960000002"] and any("can't tell" in m for m in msgs)
    # without J-Link's tool no probe has a name
    text, _ = render_stations(board, _jlinks(MCULINK, NORDIC, names=""), sysfs=False)
    assert _serials(text) == ["CHANGE-ME"]


def test_init_serial_picks_a_board_whatever_it_looks_like(on_a_mac):
    import typer

    det = _jlinks(MCULINK, NORDIC, EDU)
    # as J-Link prints it, without the zeros; and for a board of no known family
    text, _ = render_stations("frdm_rw612/rw612", det, sysfs=False, serials=["1064000001"])
    assert _serials(text) == ["001064000001"] and "usb:001064000001" in text
    text, _ = render_stations(
        "nrf9160dk/nrf9160", det, sysfs=False, serials=["000050000003", "960000002"]
    )
    assert sorted(_serials(text)) == ["000050000003", "000960000002"]
    with pytest.raises(typer.BadParameter, match="no USB device with serial number 7"):
        render_stations("nrf9160dk/nrf9160", det, sysfs=False, serials=["7"])


def test_init_serial_needs_detection(tmp_path):
    from typer.testing import CliRunner

    from hillab.cli import app

    r = CliRunner().invoke(app, ["init", str(tmp_path), "--serial", "1", "--no-detect"])
    assert r.exit_code == 2 and not (tmp_path / "hillab.yaml").exists()
