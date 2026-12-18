"""Runners, open to plug-ins (decision 0025, section 6).

A runner turns an attempt into a record. It is a class registered under the ``hillab.runners``
entry point group, as drivers are under ``hillab.drivers`` (decision 0021)::

    [project.entry-points."hillab.runners"]
    robot = "acme_hillab.robot:RobotRunner"

    class RobotRunner:
        name = "robot"
        needs_station = True     # the attempt opens the station's nodes and passes the handle
        needs_entry = True       # the plan's test must name an ``entry``

        def run(self, spec, station, record):  # -> TestRecord
            ...

``needs_station``: the attempt opens its station (or simulated nodes) and passes the handle,
closing it after; otherwise ``station`` is None and the runner reaches what it needs itself.
The six built-in runners register the same way (``runners/builtin.py``). A runner runs where
the attempt runs (a worker, or in-process), under the test's timeout; an exception it raises is
the test's fault (``runner_error``, broken), as for the built-ins.

``api`` (optional): the runner API version it was written against, 1 when it doesn't say; one
this HIL Lab doesn't support doesn't load (decision 0029). ``failed()`` names the runners that
didn't load, and why.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import cache
from importlib.metadata import entry_points
from typing import Any, Protocol

from hillab import extensions
from hillab.records.models import TestRecord

GROUP = extensions.RUNNERS
NAME_RX = re.compile(r"^[a-z][a-z0-9_-]*$")
log = logging.getLogger(__name__)


class Runner(Protocol):
    name: str
    needs_station: bool
    needs_entry: bool

    def run(self, spec: Any, station: Any, record: TestRecord) -> TestRecord: ...


@dataclass
class Found:
    runner: Runner
    source: str  # the distribution and version that provide it, or the entry point's value


_failed: dict[str, str] = {}  # name -> why it didn't load


@cache
def _all() -> dict[str, Found]:
    out: dict[str, Found] = {}
    _failed.clear()
    for ep in entry_points(group=GROUP):
        if not NAME_RX.match(ep.name):
            _failed[ep.name] = "not a valid name"
            log.warning("runner %r (%s): not a valid name, ignored", ep.name, ep.value)
            continue
        if ep.name in out:
            log.warning(
                "runner %r: %s ignored, %s registered it first",
                ep.name,
                ep.value,
                out[ep.name].source,
            )
            continue
        try:
            cls = ep.load()
            runner = cls() if isinstance(cls, type) else cls
        except Exception as e:  # a broken plug-in must not take the others down
            _failed[ep.name] = f"{type(e).__name__}: {e}"
            log.warning("runner %r (%s) failed to load: %s", ep.name, ep.value, e)
            continue
        if getattr(runner, "name", ep.name) != ep.name or not callable(
            getattr(runner, "run", None)
        ):
            _failed[ep.name] = f"needs name {ep.name!r} and a run() method"
            log.warning("runner %r (%s): %s", ep.name, ep.value, _failed[ep.name])
            continue
        refused = extensions.api_refusal(GROUP, runner)
        if refused:
            _failed[ep.name] = refused
            log.warning("runner %r (%s): %s", ep.name, ep.value, refused)
            continue
        dist = getattr(ep, "dist", None)
        out[ep.name] = Found(runner, f"{dist.name} {dist.version}" if dist else ep.value)
    return out


def get(name: str) -> Runner | None:
    found = _all().get(name)
    return found.runner if found else None


def names() -> list[str]:
    return sorted(_all())


def found() -> list[Found]:
    """Every runner that loaded, by name."""
    return [f for _, f in sorted(_all().items())]


def failed() -> dict[str, str]:
    """Runners that are registered but didn't load, name -> why."""
    _all()
    return dict(_failed)


def clear() -> None:
    """Forget what was loaded (tests that install a runner)."""
    _all.cache_clear()
    _failed.clear()
