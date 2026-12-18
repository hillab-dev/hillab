"""The slot table: one record per slot, from which the registry, the inventory and the agent
take what they know about slots."""

from __future__ import annotations

import pytest

from hillab.station.drivers import registry, slots
from hillab.station.drivers.base import ActionLog, Flash, Power
from hillab.station.handle import Node
from hillab.station.inventory import Device, Instrument


def test_the_table_gives_what_the_separate_lists_gave():
    assert registry.SLOTS == ("power", "console", "flash", "gpio", "meter", "instrument")
    assert {
        "power": Power,
        "flash": Flash,
        "gpio": slots.Gpio,
        "meter": slots.Meter,
    } == slots.PROTOCOLS
    assert slots.REMOTE == {
        "power": ("on", "off", "cycle"),
        "flash": ("flash", "erase", "reset", "device_id"),
        "gpio": ("set", "get", "wait_edge"),
        "meter": ("read", "sample"),
    }
    assert slots.INSTRUMENT_KINDS == ("meter", "instrument")
    assert slots.DEVICE_SLOTS == ("power", "console", "flash", "gpio")
    assert [s.name for s in slots.TABLE if s.always] == ["power", "flash"]


def test_every_device_slot_is_a_device_field_and_every_handle_a_node_attribute():
    for name in slots.DEVICE_SLOTS:
        assert name in Device.model_fields
    node = Node("dut", None, {}, object(), object(), None, ActionLog())
    for s in slots.TABLE:
        if s.handle is not None:
            assert s.handle in vars(node) or hasattr(Node, s.handle), s.name
        if s.remote and s.handle is None:  # the node offers the methods itself
            assert all(hasattr(Node, op) or op == "device_id" for op in s.remote), s.name
        if s.protocol is not None:
            assert all(hasattr(s.protocol, op) for op in s.remote), s.name


def test_an_instruments_kind_is_checked_against_the_table():
    assert Instrument(id="m", kind="meter", driver="fake").kind == "meter"
    with pytest.raises(ValueError, match="not one of meter, instrument"):
        Instrument(id="p", kind="power", driver="fake")
