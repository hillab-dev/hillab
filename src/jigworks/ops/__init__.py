"""Operating a coordinator (decision 0017, section 3): readiness, sd_notify, health, backup and
restore. Stream O fills it."""

from __future__ import annotations

from typing import Any


def ready(daemon: Any) -> None:
    """At the end of ``Daemon.start()``: ``READY=1`` and ``/readyz``. Stream O: nothing yet."""


def stopping(daemon: Any) -> None:
    """At the start of ``Daemon.stop()``: ``STOPPING=1``. Stream O: nothing yet."""
