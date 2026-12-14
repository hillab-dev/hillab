"""Operating a coordinator (decision 0017, section 3): readiness, sd_notify, health, backup and
restore.

The daemon calls ``ready`` at the end of ``start()`` and ``stopping`` at the start of
``stop()``; both tell systemd (``Type=notify``) and set what ``/readyz`` reports."""

from __future__ import annotations

from typing import Any

from jigworks.util.sdnotify import notify

# set on the daemon: "starting" until ready(), "ready", then "stopping" from stopping()
PHASE_ATTR = "ops_phase"


def phase(daemon: Any) -> str:
    """``starting``, ``ready`` or ``stopping``."""
    if daemon.stop_event.is_set():
        return "stopping"
    return getattr(daemon, PHASE_ATTR, "starting")


def ready(daemon: Any) -> None:
    """At the end of ``Daemon.start()``: ``READY=1``, and ``/readyz`` may say ready."""
    setattr(daemon, PHASE_ATTR, "ready")
    notify("READY=1")


def stopping(daemon: Any) -> None:
    """At the start of ``Daemon.stop()``: ``STOPPING=1``, and health checks fail."""
    setattr(daemon, PHASE_ATTR, "stopping")
    notify("STOPPING=1")
