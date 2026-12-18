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

from pathlib import Path
from typing import Any, Protocol

from hillab.extensions import REPORTERS
from hillab.records.models import RunRecord
from hillab.records.writer import ResultsTree
from hillab.util.registry import Registry

GROUP = REPORTERS
RESERVED = frozenset({"html"})  # ``hillab report``'s own site


class Exporter(Protocol):
    name: str

    def write(self, run: RunRecord, tree: ResultsTree, out_dir: Path) -> list[Path]: ...


registry: Registry[Any] = Registry.of(GROUP)


def get(name: str) -> Exporter | None:
    """The exporter for format ``name``, made from its class; None for ``html`` or an unknown
    one."""
    if name in RESERVED:
        return None
    obj = registry.get(name)
    if obj is None:
        return None
    return obj() if isinstance(obj, type) else obj


def names() -> list[str]:
    return [n for n in registry.names() if n not in RESERVED]


def clear() -> None:
    """Forget what was loaded (tests that install an exporter)."""
    registry.clear()
