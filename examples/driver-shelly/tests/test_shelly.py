"""The Shelly drivers against a simulated plug: on their own, through HIL Lab's registry, and
through an agent (decision 0021). Run from the repository's root, with the package installed:

    uv pip install -e examples/driver-shelly
    uv run pytest examples/driver-shelly/tests
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from hillab_shelly import ShellyMeter, ShellyPower

from hillab.station.drivers import registry
from hillab.station.drivers.base import ActionLog, DriverError
from hillab.station.handle import open_station
from hillab.station.inventory import Inventory
from hillab.testkit.diagnosers import diagnose_exception

sys.path.insert(0, str(Path(__file__).parent))
from simplug import SimPlug


@pytest.fixture
def plug():
    with SimPlug() as p:
        yield p


def test_installed_drivers_register_under_their_slots():
    found = {(d.slot, d.name): d for d in registry.drivers()}
    if ("power", "shelly") not in found:
        pytest.skip("the package isn't installed (uv pip install -e examples/driver-shelly)")
    assert found[("power", "shelly")].cls is ShellyPower
    assert found[("meter", "shelly")].cls is ShellyMeter
    assert found[("power", "shelly")].source.startswith("hillab-shelly ")
    assert found[("power", "shelly")].maturity == "proven"


def test_power_switches_the_plug_and_cycles_it(plug):
    power = ShellyPower(plug.host, off_time=0.2, actions=ActionLog())
    power.off()
    assert plug.output is False
    power.on()
    power.cycle()
    assert plug.output is True
    (t_off, off), (t_on, on) = plug.changes[-2:]
    # off for off_time, less one tick of Windows' 15.6 ms clock between the two stamps
    assert (off, on) == (False, True) and t_on - t_off >= 0.2 - 0.02
    assert power.self_check()[0][0] is True
    assert "S4PL-00116US gen4" in power.self_check()[0][1]


def test_a_relay_that_reports_its_new_state_late_still_switches():
    # the real plug read back "off" 0.4 s after Switch.Set on, once in a run
    with SimPlug(relay_delay=0.4) as p:
        power = ShellyPower(p.host, off_time=0)
        power.off()
        power.on()
        assert p.output is True


def test_a_relay_that_never_switches_is_an_error(monkeypatch):
    monkeypatch.setattr("hillab_shelly.SETTLE", 0.3)
    with SimPlug(relay_delay=5) as p, pytest.raises(DriverError, match="still on"):
        ShellyPower(p.host).off()


def test_powers_console_says_whether_the_consoles_port_goes_with_the_plug(plug):
    """As uhubctl's setting: false when the board's debug bridge is powered by the bench host
    (the FRDM-IMX93's), so the console keeps reading through a power cycle."""
    assert ShellyPower(plug.host).powers_console is True
    assert ShellyPower(plug.host, powers_console=False).powers_console is False


def test_nested_params_are_compact_json_with_spaces_as_percent_20(monkeypatch):
    """The plug keeps a `+` literally: an SSID with a space set through it came out as
    "819+Paramount"."""
    from hillab_shelly import ShellyRpc

    uris: list[str] = []
    rpc = ShellyRpc("192.0.2.1")
    monkeypatch.setattr(rpc, "_get", lambda uri, auth: uris.append(uri) or {})
    rpc.call("Wifi.SetConfig", config={"sta": {"ssid": "819 Paramount"}})
    assert "+" not in uris[0] and "%20" in uris[0]
    assert "%3A%20" not in uris[0]  # compact: no space after the colons


def test_a_password_protected_plug(tmp_path, monkeypatch):
    with SimPlug(password="hunter22") as p:
        monkeypatch.setenv("PLUG_PW", "hunter22")
        ShellyPower(p.host, password="env:PLUG_PW").off()
        assert p.output is False
        for pw in (None, "wrong"):
            with pytest.raises(DriverError) as e:
                ShellyPower(p.host, password=pw).on()
            assert e.value.code == "plug_auth_failed"
        d = diagnose_exception(e.value, "setup", "setup", False)
        assert (d.code, d.kind) == ("plug_auth_failed", "test")  # the inventory's fault


def test_an_unreachable_plug_is_the_benchs_fault():
    with SimPlug() as p:
        host = p.host
    with pytest.raises(DriverError) as e:
        ShellyPower(host, timeout=1).cycle()
    assert e.value.code == "plug_unreachable"
    d = diagnose_exception(e.value, "setup", "setup", False)
    assert (d.code, d.kind) == ("power_failed", "station")


def test_the_meter_reads_the_sockets_current(plug):
    meter = ShellyMeter(plug.host)
    assert meter.read() == pytest.approx(0.042)
    series = meter.sample("2Hz", "1s")
    assert len(series) == 2 and series.mean() == pytest.approx(0.042)
    plug.output = False
    assert meter.read() == 0.0
    with pytest.raises(DriverError) as e:
        meter.sample("10kHz", "1s")
    assert e.value.code == "bad_config"


def _inventory(tmp_path: Path, host: str) -> Path:
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "stations.yaml").write_text(
        f"""\
lab: bench
stations:
  - id: plug-a
    devices:
      - role: dut
        target: nrf52840dk/nrf52840
        power: {{ driver: shelly, host: "{host}", off_time: 0.1 }}
    instruments:
      - {{ id: plug, kind: meter, driver: shelly, host: "{host}" }}
""",
        encoding="utf-8",
    )
    return tmp_path / "lab"


def test_a_station_with_the_plug(plug, tmp_path):
    if registry.lookup("power", "shelly") is None:
        pytest.skip("the package isn't installed")
    inv = Inventory.load(_inventory(tmp_path, plug.host))
    h = open_station(inv.get("plug-a"), open_consoles=False)
    try:
        h.dut.power.cycle()
        assert h.dut.meter is h.dut.instruments["plug"]
        assert h.dut.meter.read() == pytest.approx(0.042)
        assert any(c[1] and "shelly" in c[2] for c in h.dut.self_check())
    finally:
        h.close()


def test_through_an_agent(plug, tmp_path):
    """The coordinator calls the plug through the agent's generic call; an error the agent's
    driver raises keeps its diagnosis."""
    if registry.lookup("power", "shelly") is None:
        pytest.skip("the package isn't installed")
    try:
        from tests.helpers.agent import loopback_agent
    except ImportError:
        pytest.skip("run from the HIL Lab repository's root")
    inv = Inventory.load(_inventory(tmp_path, plug.host))
    with loopback_agent(inv, tmp_path / "lb") as lb:
        assert {"power.shelly", "meter.shelly"} <= set(lb.agent.profile()["drivers"])
        h = open_station(lb.inventory.get("bench/plug-a"), open_consoles=False)
        try:
            h.dut.power.cycle()
            assert plug.changes[-1][1] is True
            assert h.dut.instruments["plug"].read() == pytest.approx(0.042)
            assert len(h.dut.meter.sample("2Hz", "1s")) == 2
            plug.server.shutdown()  # the plug drops off the network mid-lease
            plug.server.server_close()
            with pytest.raises(DriverError) as e:
                h.dut.power.off()
            assert e.value.code == "plug_unreachable"
            assert e.value.diagnosis == ("power_failed", "station")
        finally:
            h.close()


def test_the_plug_is_shared_equipment():
    from hillab_shelly import ShellyMeter, ShellyPower

    for cls in (ShellyPower, ShellyMeter):
        (ref,) = cls.equipment({"host": "192.168.8.215", "switch": 0})
        assert ref.id == "plug:192.168.8.215" and ref.behind is None
    assert ShellyPower.equipment({}) == []


def test_the_plug_says_when_it_goes_and_when_it_was_power_cycled(plug, monkeypatch):
    monkeypatch.setenv("PLUG_PASSWORD", "secret")
    settings = {"host": plug.host, "password": "env:PLUG_PASSWORD"}
    piece = f"plug:{plug.host}"
    seen, check = ShellyPower.equipment_seen, ShellyMeter.equipment_check
    first = seen(piece, settings)
    assert first and seen(piece, settings) == first
    plug.started += 3  # its clock and ours drift
    assert seen(piece, settings) == first
    plug.started = time.monotonic()  # its power went and came back
    assert seen(piece, settings) not in (first, None, "")
    assert check(piece, settings) == (True, f"shelly {plug.host} answers: switch:0 on")
    assert plug.changes == []  # neither switches anything

    plug.password = "another"
    assert seen(piece, settings) == ""  # it's there: that it went can't be said
    assert check(piece, settings)[0] is False


def test_a_plug_that_doesnt_answer_has_gone_and_is_at_fault_itself():
    with SimPlug() as p:
        host = p.host
    assert ShellyPower.equipment_seen(f"plug:{host}", {"host": host}) is None
    assert ShellyPower.equipment_check(f"plug:{host}", {"host": host})[0] is False
    with pytest.raises(DriverError) as e:
        ShellyPower(host, timeout=1).on()
    assert e.value.equipment == f"plug:{host}"


def test_a_plug_that_lost_its_power_twice_comes_back_by_itself(tmp_path, monkeypatch):
    """The plug itself, looked at as an agent does, and the coordinator's book of faults."""
    from hillab.sched.equipment import EquipmentBook, lab_pieces
    from hillab.station import equipment

    if registry.lookup("power", "shelly") is None:
        pytest.skip("the package isn't installed")
    monkeypatch.setattr(equipment, "LOOK_S", 0.05)
    monkeypatch.setattr(equipment, "LOOK_AGAIN_S", 0.05)

    with SimPlug() as first:
        inv = Inventory.load(_inventory(tmp_path, first.host))
        pieces, watch = equipment.of_inventory(inv), equipment.Watch()
        latest = lab_pieces({"bee": [p.as_json() for p in pieces]})
        book = EquipmentBook(lambda: latest, tmp_path / "book")
        pid = f"bee/plug:{first.host}"
        back: list[str] = []

        def until(what) -> None:
            end = time.monotonic() + 20
            while not what():
                assert time.monotonic() < end, book.events(pid)
                back.extend(book.observe(lab_pieces({"bee": watch.report(inv.stations, pieces)})))
                time.sleep(0.05)

        until(lambda: book.state(pid).seen)
        port = first.server.server_address[1]
    until(lambda: book.state(pid).state == "suspect")
    with SimPlug(port=port) as again:
        again.started = time.monotonic()
        until(lambda: book.state(pid).seen)
        assert back == []
    until(lambda: book.state(pid).state == "quarantined")
    assert book.held("bench/plug-a")
    with SimPlug(port=port):
        until(lambda: back)
    assert back == [pid]
    assert {e["code"] for e in book.events(pid) if e["kind"] == "fault"} == {"equipment_gone"}
