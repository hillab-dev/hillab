"""The driver registry (decision 0021): entry points, module:Class paths, how drivers open."""

from __future__ import annotations

from importlib.metadata import EntryPoint
from typing import Any

import pytest

from jigworks.station.drivers import make, registry
from jigworks.station.drivers.base import ActionLog, DriverError, ExecResult
from jigworks.station.inventory import Device


class LabPower:
    """A driver kept in a lab's repository, named by module:Class."""

    slot = "power"
    name = "labpower"

    def __init__(self, outlet: int, actions: ActionLog, serial: str | None = None):
        self.outlet, self.actions, self.serial = outlet, actions, serial

    def on(self) -> None: ...
    def off(self) -> None: ...
    def cycle(self) -> None: ...


class Mislabelled:
    slot = "gpio"
    name = "other"


def _device(**caps: Any) -> Device:
    return Device.model_validate({"role": "dut", "target": "t", "serial": "SN1", **caps})


def test_every_builtin_driver_is_registered_under_its_own_slot_and_name():
    found = {(d.slot, d.name) for d in registry.drivers()}
    assert {("power", "uhubctl"), ("console", "serial"), ("flash", "west")} <= found
    assert {("gpio", "gpiod"), ("meter", "ppk2"), ("power", "none")} <= found
    for d in registry.drivers():
        assert (d.cls.slot, d.cls.name) == (d.slot, d.name)
    # Jigworks's own come from its distribution (another package's may be installed too:
    # examples/driver-shelly in CI)
    assert all(
        d.source.startswith("jigworks ")
        for d in registry.drivers()
        if d.cls.__module__.startswith("jigworks.")
    )
    assert registry.failed() == {}


def test_a_module_class_path_opens_a_driver_not_installed():
    path = f"{__name__}:LabPower"
    dev = _device(power={"driver": path, "outlet": 3})
    power = make("power", dev.power, dev, ActionLog())
    assert isinstance(power, LabPower)
    assert (power.outlet, power.serial) == (3, "SN1")  # serial: it names it, so it gets it
    # an unmarked class is experimental, and its use is logged
    log = ActionLog()
    make("power", dev.power, dev, log)
    assert [a.action for a in log.entries] == ["experimental"]


def test_a_class_for_another_slot_is_refused():
    with pytest.raises(DriverError) as e:
        registry.find("power", f"{__name__}:Mislabelled")
    assert e.value.code == "bad_config"


def test_unknown_drivers_and_paths_are_unknown_driver():
    for name in ("nosuch", "nosuch.module:Thing", f"{__name__}:Nothing"):
        with pytest.raises(DriverError) as e:
            registry.find("power", name)
        assert e.value.code == "unknown_driver"
    assert registry.lookup("power", "nosuch") is None


def test_only_what_the_constructor_names_is_passed():
    def exec_(argv, timeout):
        return ExecResult(0, "")

    dev = _device(power={"driver": "uhubctl", "hub": "1-1", "port": 2})
    power = make("power", dev.power, dev, ActionLog(), exec_=exec_)
    assert power.exec is exec_  # uhubctl names exec_
    # serial: west names it; esptool doesn't, and a serial in its settings is dropped
    dev = _device(flash={"driver": "west"})
    assert make("flash", dev.flash, dev, ActionLog()).serial == "SN1"
    dev = _device(flash={"driver": "esptool", "port": "/dev/ttyUSB0", "serial": "x"})
    assert make("flash", dev.flash, dev, ActionLog()).port == "/dev/ttyUSB0"


def test_absent_slots():
    dev = _device()
    assert make("power", None, dev, ActionLog()).name == "none"
    assert make("flash", None, dev, ActionLog()).name == "none"
    assert make("console", None, dev, ActionLog()) is None
    assert make("gpio", None, dev, ActionLog()) is None


def test_broken_and_mislabelled_entry_points_are_left_out(monkeypatch):
    eps = [
        EntryPoint("power.broken", "no.such.module:Thing", registry.GROUP),
        EntryPoint("gpio.other", f"{__name__}:LabPower", registry.GROUP),
        EntryPoint("nonsense", f"{__name__}:LabPower", registry.GROUP),
        EntryPoint("power.labpower", f"{__name__}:LabPower", registry.GROUP),
    ]
    monkeypatch.setattr(registry, "entry_points", lambda group: eps)
    registry.reset()
    try:
        assert [(d.slot, d.name) for d in registry.drivers()] == [("power", "labpower")]
        failed = registry.failed()
        assert set(failed) == {"power.broken", "gpio.other", "nonsense."}
        with pytest.raises(DriverError) as e:
            registry.find("power", "broken")
        assert "did not load" in str(e.value)
    finally:
        registry.reset()


def test_a_missing_setting_is_bad_config():
    dev = _device(console={"driver": "serial"})
    with pytest.raises(DriverError) as e:
        make("console", dev.console, dev, ActionLog())
    assert e.value.code == "bad_config"
    assert "port" in str(e.value)


def test_a_bad_value_is_bad_config_and_names_the_setting():
    dev = _device(power={"driver": "uhubctl", "hub": "1-1", "port": 2, "off_time": "soon"})
    with pytest.raises(DriverError) as e:
        make("power", dev.power, dev, ActionLog())
    assert e.value.code == "bad_config"
    assert "off_time" in str(e.value)


def test_a_setting_the_driver_lacks_is_ignored_not_passed():
    dev = _device(power={"driver": "uhubctl", "hub": "1-1", "port": 2, "label": "4"})
    power = make("power", dev.power, dev, ActionLog())  # uhubctl takes no **kwargs
    assert power.port == "2"  # uhubctl keeps its port as text
    checked = registry.check_settings("power", "uhubctl", dev.power.settings)
    assert (checked.errors, checked.ignored) == ([], ["label"])


def test_the_fakes_take_any_setting():
    checked = registry.check_settings("power", "fake", {"board": "b", "anything": 1})
    assert (checked.errors, checked.ignored) == ([], [])


def test_an_explicit_settings_model_wins():
    from pydantic import BaseModel

    class Settings(BaseModel):
        outlet: int

    class Strict(LabPower):
        pass

    Strict.Settings = Settings  # type: ignore[attr-defined]
    assert registry.settings_model(Strict) is Settings
    assert registry.settings_model(LabPower).model_fields.keys() == {"outlet", "serial"}


def test_an_inventory_with_a_bad_setting_does_not_load_and_one_it_lacks_warns(tmp_path):
    from jigworks.station.inventory import Inventory, InventoryError

    def write(power: str) -> None:
        (tmp_path / "s.yaml").write_text(
            "lab: l\nstations:\n  - id: a\n    devices:\n      - role: dut\n        target: t\n"
            f"        power: {power}\n"
        )

    write('{driver: uhubctl, hub: "1-1", port: 3, label: "4"}')
    inv = Inventory.load(tmp_path)
    assert len(inv.warnings) == 1 and "'label'" in inv.warnings[0]
    write("{driver: uhubctl, port: 3}")  # no hub
    with pytest.raises(InventoryError) as e:
        Inventory.load(tmp_path)
    assert "station a: dut.power (uhubctl): hub" in str(e.value)
    write("{driver: not-installed-here, anything: 1}")  # an agent may have it
    assert Inventory.load(tmp_path).warnings == []


class PlugPower(LabPower):
    diagnoses = {
        "plug_unreachable": ("power_failed", "station"),
        "plug_password_wrong": ("bad_config", "test"),
    }


class Rebrander(LabPower):
    diagnoses = {"device_gone": ("device_gone", "code")}  # a core code, made the code's fault


def test_a_drivers_own_codes_are_diagnosed_by_its_table():
    from jigworks.testkit.diagnosers import diagnose_exception

    registry.reset()
    try:
        registry.find("power", f"{__name__}:PlugPower")
        d = diagnose_exception(
            DriverError("wrong password", code="plug_password_wrong"), "p", "test", True
        )
        assert (d.code, d.kind) == ("bad_config", "test")
        d = diagnose_exception(DriverError("no answer", code="plug_unreachable"), "p", "test", True)
        assert (d.code, d.kind) == ("power_failed", "station")
        d = diagnose_exception(DriverError("??", code="nobody_knows"), "p", "test", True)
        assert (d.code, d.kind) == ("nobody_knows", "station")
    finally:
        registry.reset()


def test_a_driver_may_not_redefine_a_core_code():
    with pytest.raises(DriverError) as e:
        registry.find("power", f"{__name__}:Rebrander")
    assert e.value.code == "bad_config" and "device_gone" in str(e.value)


def test_an_agents_mapping_crosses_the_wire():
    """The coordinator may not have the agent's driver: the error carries its diagnosis."""
    from jigworks.remote.protocol import error_json, raise_error
    from jigworks.testkit.diagnosers import diagnose_exception

    registry.reset()
    try:
        registry.find("power", f"{__name__}:PlugPower")
        wire = error_json(DriverError("wrong password", code="plug_password_wrong"))
    finally:
        registry.reset()  # the coordinator's side: no such driver here
    assert wire["diagnosis"] == ["bad_config", "test"]
    with pytest.raises(DriverError) as e:
        raise_error(wire)
    d = diagnose_exception(e.value, "p", "test", True)
    assert (d.code, d.kind) == ("bad_config", "test")


def test_a_string_setting_written_as_a_number_loads():
    """Review finding: `offset: 0x10000` is the int 65536 in YAML; drivers took str() of it
    themselves before their settings were checked, so it must still load."""
    check = registry.check_settings(
        "flash", "esptool", {"port": "/dev/ttyUSB0", "offset": 0x10000, "chip": "esp32c3"}
    )
    assert check.errors == []  # the driver gets it as written, as before


def test_a_module_class_path_that_fails_to_import_is_unknown_driver(tmp_path, monkeypatch):
    """Review finding: any import failure (not only ImportError) is that driver's, so one
    station fails instead of the whole inventory's load."""
    (tmp_path / "brokendriver.py").write_text("raise RuntimeError('no license server')\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(DriverError) as e:
        registry.find("power", "brokendriver:Relay")
    assert e.value.code == "unknown_driver" and "no license server" in str(e.value)
    assert registry.lookup("power", "brokendriver:Relay") is None


def test_a_meter_is_the_inventorys_kind_not_the_classs(tmp_path, monkeypatch):
    """Review finding: a module:Class meter with no `slot` attribute is still `dut.meter`."""
    from jigworks.station.handle import open_station
    from jigworks.station.inventory import Inventory

    (tmp_path / "labmeter.py").write_text(
        "class Meter:\n"
        "    def __init__(self, amps: float = 0.5):\n"
        "        self.amps = amps\n"
        "    def read(self, duration='10ms'):\n"
        "        return self.amps\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "stations.yaml").write_text(
        "lab: bench\n"
        "stations:\n"
        "  - id: m\n"
        "    devices:\n"
        "      - { role: dut, target: t/none }\n"
        "    instruments:\n"
        "      - { id: m1, kind: meter, driver: 'labmeter:Meter', amps: 0.25 }\n"
    )
    h = open_station(Inventory.load(tmp_path / "lab").get("m"), open_consoles=False)
    try:
        assert h.dut.meter is h.dut.instruments["m1"] and h.dut.meter.read() == 0.25
    finally:
        h.close()
