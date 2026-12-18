"""Report exporters: one run's results in another format, beside the HTML report.

An exporter is a class registered under the ``hillab.reporters`` entry point group, as runners
are under ``hillab.runners``::

    [project.entry-points."hillab.reporters"]
    sarif = "acme_hillab.sarif:SarifExporter"

    class SarifExporter:
        name = "sarif"

        def write(self, run, tree, out_dir):  # -> list[Path]: the files it wrote
            ...

``run`` is the run's ``RunRecord``, ``tree`` the ``ResultsTree`` it lives in (for the jobs'
test records: ``tree.job_dir(run.run_id, job.job_id)``) and ``out_dir`` a directory that
exists. An exporter reads only records, never the index, workers or stations, so it works on
any copy of a results tree.

The HTML report is not an exporter: it is a site over every run in a home (``generate.py``),
not one run's file. ``hillab report`` builds it by default and runs an exporter with
``--format``. The built-in JUnit XML exporter registers the same way (``report/junit.py``).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import cache
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol

from hillab.records.models import RunRecord
from hillab.records.writer import ResultsTree

GROUP = "hillab.reporters"
NAME_RX = re.compile(r"^[a-z][a-z0-9_-]*$")
RESERVED = frozenset({"html"})  # ``hillab report``'s own site
log = logging.getLogger(__name__)


class Exporter(Protocol):
    name: str

    def write(self, run: RunRecord, tree: ResultsTree, out_dir: Path) -> list[Path]: ...


@dataclass
class Found:
    exporter: Exporter
    source: str  # the entry point's value: where it came from


@cache
def _all() -> dict[str, Found]:
    out: dict[str, Found] = {}
    for ep in entry_points(group=GROUP):
        if not NAME_RX.match(ep.name) or ep.name in RESERVED:
            log.warning("reporter %r (%s): not a valid name, ignored", ep.name, ep.value)
            continue
        if ep.name in out:
            log.warning(
                "reporter %r: %s ignored, %s registered it first",
                ep.name,
                ep.value,
                out[ep.name].source,
            )
            continue
        try:
            cls = ep.load()
            exporter = cls() if isinstance(cls, type) else cls
        except Exception as e:  # a broken plug-in must not take the others down
            log.warning("reporter %r (%s) failed to load: %s", ep.name, ep.value, e)
            continue
        if getattr(exporter, "name", ep.name) != ep.name or not callable(
            getattr(exporter, "write", None)
        ):
            log.warning(
                "reporter %r (%s): needs name %r and a write() method", ep.name, ep.value, ep.name
            )
            continue
        out[ep.name] = Found(exporter, ep.value)
    return out


def get(name: str) -> Exporter | None:
    found = _all().get(name)
    return found.exporter if found else None


def names() -> list[str]:
    return sorted(_all())


def clear() -> None:
    """Forget what was loaded (tests that install an exporter)."""
    _all.cache_clear()
