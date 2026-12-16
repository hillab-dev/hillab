"""The built-in runners, registered under ``jigworks.runners`` like a plug-in's (decision 0025,
section 6). Each adapts its module's ``run`` to the registry's shape."""

from __future__ import annotations

from typing import Any

from jigworks.records.models import TestRecord


class JigworksRunner:
    """The test kit: phases and declared measurements (``entry: path.py:name``)."""

    name = "jigworks"
    needs_station = True
    needs_entry = True

    def run(self, spec: Any, station: Any, record: TestRecord) -> TestRecord:
        from jigworks.runners import jigworks as kit

        return kit.run(spec, station, record)


class PytestRunner:
    """pytest tests against the attempt's node (``entry``: a file, directory or node id)."""

    name = "pytest"
    needs_station = True
    needs_entry = True

    def run(self, spec: Any, station: Any, record: TestRecord) -> TestRecord:
        from jigworks.runners import pytest_runner

        return pytest_runner.run(spec, station, record)


class PtestRunner:
    """A Yocto image's ptests, on its board or in QEMU."""

    name = "ptest"
    needs_station = True
    needs_entry = False

    def run(self, spec: Any, station: Any, record: TestRecord) -> TestRecord:
        from jigworks.runners import ptest

        return ptest.run(spec, station, record)


class OeqaRunner:
    """Yocto's ``testimage``: on a board, its host runs the exported tests against the node; in
    QEMU, kas runs them itself."""

    name = "oeqa"
    needs_entry = False

    def needs_station(self, spec: Any) -> bool:
        return spec.provider == "lab"

    def run(self, spec: Any, station: Any, record: TestRecord) -> TestRecord:
        from jigworks.runners import oeqa

        if station is not None:
            return oeqa.run_on_board(spec, station, record)
        return oeqa.run(spec, record)


class TwisterRunner:
    """Zephyr's Twister, which builds and runs its own tests."""

    name = "twister"
    needs_station = False
    needs_entry = False
    wants_store = True

    def run(self, spec: Any, station: Any, record: TestRecord, store: Any = None) -> TestRecord:
        from jigworks.runners import twister

        return twister.run(spec, record, store)


class CommandRunner:
    """A command that writes JUnit XML to ``$JIGWORKS_OUT``."""

    name = "command"
    needs_station = False
    needs_entry = False

    def run(self, spec: Any, station: Any, record: TestRecord) -> TestRecord:
        from jigworks.runners import command

        return command.run(spec, record)
