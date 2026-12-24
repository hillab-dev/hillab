"""``t``: what every phase receives."""

from __future__ import annotations

import logging
import mimetypes
import shutil
import time
from pathlib import Path
from typing import Any

from hillab.records.models import CaseRecord
from hillab.station.drivers.base import FlashImage
from hillab.station.handle import Node, StationHandle
from hillab.util.hosttime import here
from hillab.util.quantity import parse_unit


class MeasurementError(KeyError):
    pass


class Points(list[tuple[dict[str, Any], Any]]):
    """A dimensioned measurement's values so far: ``[(at, value), ...]``; one per coordinate,
    the last value for a repeated coordinate winning."""

    def append(self, item: tuple[dict[str, Any], Any]) -> None:
        at, _ = item
        for i, (old, _v) in enumerate(self):
            if old == at:
                self[i] = item
                return
        super().append(item)


class TestContext:
    __test__ = False

    def __init__(
        self,
        station: StationHandle,
        artifact: FlashImage | None,
        attachments_dir: Path,
        *,
        target: str | None = None,
        variant: str | None = None,
        provider: str | None = None,
        test_id: str = "",
        seed: int | None = None,
        params: dict[str, Any] | None = None,
    ):
        self.station = station
        self.artifact = artifact
        self._meter_samples = 0
        self.attachments_dir = attachments_dir
        self.target = target
        self.variant = variant
        self.provider = provider
        self.test_id = test_id
        self.seed = seed
        self.params = params or {}
        self.log = logging.getLogger(f"hillab.test.{test_id}")
        self._declared: dict[str, Any] = {}
        self._values: dict[str, Any] = {}
        self._attachments: list[str] = []
        self._series_started_at: dict[str, str] = {}
        self._phase: str | None = None
        self._cases: list[CaseRecord] = []

    # nodes
    @property
    def dut(self) -> Node:
        return self.station.dut

    def node(self, role: str) -> Node:
        return self.station.node(role)

    @property
    def network(self) -> Any:
        """The topology's simulated network (an ``ip``/``ethernet`` medium on native_sim):
        ``address(role)``, ``host_address``, ``run(argv)``."""
        net = self.station.extra.get("network")
        if net is None:
            raise AttributeError("this test's topology has no simulated ip medium")
        return net

    @property
    def meter(self) -> Any:
        """The dut's meter; every ``sample()`` is attached to the test as CSV."""
        return _AttachingMeter(self.dut.meter, self)

    # time
    def clock(self) -> float:
        """Now, in seconds, on the test's own clock. A remote bench host's gpio and meter times
        are on another clock: comparing them with this raises ClockMismatch."""
        return here(test=True)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    # measurements
    def measure(self, name: str, value: Any, **at: Any) -> None:
        """Record a declared measurement. Numbers are SI base units; strings may carry units.
        One with dimensions takes a value per point: ``t.measure("rssi", -61, channel=11)``."""
        m = self._declared.get(name)
        if m is None:
            raise MeasurementError(
                f"measurement {name!r} is not declared on phase {self._phase!r}; add @measures(Measurement({name!r}))"
            )
        self._put(m, value, at)

    def _put(self, m: Any, value: Any, at: dict[str, Any]) -> None:
        dims: tuple[str, ...] = tuple(getattr(m, "dimensions", None) or ())
        if not dims:
            if at:
                raise MeasurementError(
                    f"measurement {m.name!r} has no dimensions; declare them with "
                    f".with_dimensions({', '.join(map(repr, at))})"
                )
            self._values[m.name] = value
            return
        if set(at) != set(dims):
            raise MeasurementError(
                f"measurement {m.name!r} is measured at {', '.join(dims)}; got "
                f"{', '.join(at) or 'none'}"
            )
        points = self._values.setdefault(m.name, Points())
        points.append(({d: at[d] for d in dims}, value))

    # attachments
    def add_cases(self, group: str, cases: list[CaseRecord]) -> None:
        """Add results the test collected itself (e.g. ``testkit.unity``) to the record's
        results tree, as ``group``'s children."""
        self._cases.append(CaseRecord(name=group, children=list(cases)))

    def attach(self, name: str, data: bytes | str | Path, mime: str | None = None) -> str:
        """Attach a file (path) or content (bytes/str) to the current phase."""
        folder = self.attachments_dir / self._folder()
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / name
        if isinstance(data, Path):
            shutil.copyfile(data, dest)
        elif isinstance(data, bytes):
            dest.write_bytes(data)
        else:
            dest.write_text(data, encoding="utf-8")
        mime = mime or mimetypes.guess_type(name)[0] or "application/octet-stream"
        rel = dest.relative_to(self.attachments_dir.parent).as_posix()
        self._attachments.append(rel)
        return rel

    def _folder(self) -> str:
        return self._phase or "test"

    # internal: the runner sets these per phase
    def _begin_phase(self, name: str, declared: dict[str, Any]) -> None:
        self._phase = name
        self._declared = declared
        self._values = {}
        self._attachments = []
        self._series_started_at = {}


def unit_of(declared: Any) -> Any:
    return getattr(declared, "unit", parse_unit(""))


class _AttachingMeter:
    """``t.meter``: the dut's meter, attaching each series (``meter-1.csv``, ...)."""

    def __init__(self, meter: Any, t: TestContext):
        self._meter = meter
        self._t = t

    def sample(self, rate: str | float = "10kHz", duration: str | float = "1s") -> Any:
        series = self._meter.sample(rate, duration)
        self._t._meter_samples += 1
        series.attachment = self._t.attach(
            f"meter-{self._t._meter_samples}.csv", series.csv(), "text/csv"
        )
        if started := getattr(series, "started_utc", None):
            self._t._series_started_at[series.attachment] = started
        return series

    def __getattr__(self, item: str) -> Any:  # read(), and anything driver-specific
        return getattr(self._meter, item)
