"""HIL Lab: purpose-built CI/CD for embedded software.

The test kit API is importable from the top level::

    from hillab import test, phase, measures, Measurement, units
"""

from hillab.testkit import units
from hillab.testkit.api import (
    PhaseResult,
    checkpoint,
    diagnoses,
    measures,
    monitors,
    phase,
    subtest,
    test,
)
from hillab.testkit.diagnosers import Diagnosis
from hillab.testkit.measurement import Measurement

try:
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as _dist_version

    __version__ = _dist_version("hillab")
except PackageNotFoundError:  # running from a source tree that isn't installed
    __version__ = "0.0.0+unknown"

__all__ = [
    "Diagnosis",
    "Measurement",
    "PhaseResult",
    "__version__",
    "checkpoint",
    "diagnoses",
    "measures",
    "monitors",
    "phase",
    "subtest",
    "test",
    "units",
]
