"""A station's instruments, reached by id from the device they are wired to (decision 0021)."""

from __future__ import annotations

import pytest

from jigworks.station.handle import open_station
from jigworks.station.inventory import Inventory, InventoryError, Station


class Thermometer:
    """A bench instrument with no Protocol of its own: the test calls what it has."""

    slot = "instrument"
    name = "thermometer"
    maturity = "proven"

    def __init__(self, celsius: float = 21.5, actions=None):
        self.celsius = celsius
        self.closed = False

    def read(self) -> float:
        return self.celsius

    def self_check(self) -> list[tuple[bool, str]]:
        return [(True, f"reads {self.celsius} C")]

    def close(self) -> None:
        self.closed = True


def _station(tmp_path) -> Station:
    return Station.model_validate(
        {
            "id": "s1",
            "devices": [
                {
                    "role": "dut",
                    "target": "t",
                    "power": {"driver": "fake", "board": "b", "state_dir": str(tmp_path)},
                },
                {"role": "peer", "target": "t"},
            ],
            "instruments": [
                {"id": "m1", "kind": "meter", "driver": "fake", "board": "b"},
                {
                    "id": "temp",
                    "kind": "instrument",
                    "driver": f"{__name__}:Thermometer",
                    "celsius": 30,
                },
                {"id": "peer-temp", "kind": "instrument", "driver": f"{__name__}:Thermometer"},
            ],
        }
    )


def test_instruments_are_reached_by_id_on_the_device_they_are_wired_to(tmp_path):
    st = _station(tmp_path)
    st.instruments[2].wired_to = "peer"
    handle = open_station(st, open_consoles=False)
    try:
        dut = handle.node("dut")
        assert set(dut.instruments) == {"m1", "temp"}
        assert dut.meter is dut.instruments["m1"]
        assert dut.instruments["temp"].read() == 30
        assert set(handle.node("peer").instruments) == {"peer-temp"}
        assert ("temp", True, "reads 30 C") in dut.self_check()
        temp = dut.instruments["temp"]
    finally:
        handle.close()
    assert temp.closed


def test_an_instrument_kind_must_be_meter_or_instrument(tmp_path):
    (tmp_path / "s.yaml").write_text(
        "lab: l\nstations:\n  - id: a\n    devices: [{role: dut, target: t}]\n"
        "    instruments: [{id: x, kind: scope, driver: fake}]\n"
    )
    with pytest.raises(InventoryError) as e:
        Inventory.load(tmp_path)
    assert "kind 'scope' is not one of meter, instrument" in str(e.value)
