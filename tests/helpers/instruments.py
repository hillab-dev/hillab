"""A plain bench instrument for tests (decision 0021): no Protocol, methods of its own."""

from __future__ import annotations

from typing import Any


class Thermometer:
    slot = "instrument"
    name = "thermometer"
    maturity = "proven"
    remote = ("read", "set_offset")
    diagnoses = {"probe_unplugged": ("probe_unplugged", "station")}

    def __init__(self, celsius: float = 21.5, actions: Any = None):
        self.celsius = float(celsius)
        self.offset = 0.0

    def read(self) -> float:
        return self.celsius + self.offset

    def set_offset(self, offset: float) -> None:
        self.offset = float(offset)

    def unplug(self) -> None:  # not in ``remote``: never run for a coordinator
        raise AssertionError("not remote")
