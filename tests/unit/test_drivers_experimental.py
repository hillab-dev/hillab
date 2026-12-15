"""Experimental drivers are named as such (decision 0019, Phase 4 D61; 0021: from the class)."""

from __future__ import annotations

from jigworks.station.drivers import experimental_drivers, registry
from jigworks.station.drivers.base import ActionLog
from jigworks.station.inventory import Station


def _station(flash: str, meter: str | None = None) -> Station:
    data = {
        "id": "s1",
        "host": "localhost",
        "devices": [{"role": "dut", "target": "frdm_imx93", "flash": {"driver": flash}}],
    }
    if meter:
        data["instruments"] = [{"id": "m1", "kind": "meter", "driver": meter}]
    return Station.model_validate(data)


def test_fastboot_and_ppk2_are_experimental():
    assert registry.maturity(registry.find("flash", "fastboot")) == "experimental"
    assert registry.maturity(registry.find("meter", "ppk2")) == "experimental"
    assert registry.maturity(registry.find("flash", "west")) == "proven"


def test_station_lists_its_experimental_drivers():
    lines = experimental_drivers(_station("fastboot", "ppk2"))
    assert "dut.flash: fastboot is experimental (never run on a board)" in lines
    assert any(line.startswith("m1: ppk2") for line in lines)
    assert experimental_drivers(_station("west", "ina219")) == []


def test_action_log_records_experimental_use():
    log = ActionLog()
    registry.make("flash", "fastboot", {}, actions=log)
    registry.make("flash", "none", {}, actions=log)
    assert [a.action for a in log.entries] == ["experimental"]
    assert "fastboot" in log.entries[0].detail
