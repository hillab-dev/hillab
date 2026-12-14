"""Liveness and readiness (decision 0017, section 3.6): what ``/healthz`` and ``/readyz`` say.

Codes only, never messages: the routes are public.

* ``starting``: ``Daemon.start()`` hasn't finished.
* ``stopping``: the daemon is stopping (SIGTERM, ``/shutdown``).
* ``index``: ``SELECT 1`` on the index failed or took longer than ``INDEX_SLOW_S``.
* ``audit``: the audit log is on but its directory can't be written.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

from jigworks import ops

log = logging.getLogger("jigworks.health")

INDEX_SLOW_S = 2.0
CODES = ("starting", "stopping", "index", "audit")


def healthy(daemon: Any) -> bool:
    """Serving and not stopping (a request reached us, so we're serving)."""
    return ops.phase(daemon) != "stopping"


def readiness(daemon: Any) -> list[str]:
    """The failing checks, in ``CODES`` order; empty: ready."""
    failing: list[str] = []
    p = ops.phase(daemon)
    if p != "ready":
        failing.append(p)
    if not index_ok(daemon):
        failing.append("index")
    if not audit_ok(daemon):
        failing.append("audit")
    return failing


def index_ok(daemon: Any, slow_s: float = INDEX_SLOW_S) -> bool:
    """``SELECT 1`` answered within ``slow_s``. Run on its own thread, so a hung database
    makes the check fail in time instead of hanging the probe."""
    index = getattr(daemon, "index", None)
    if index is None:
        return False
    result: list[bool] = []

    def probe() -> None:
        from sqlalchemy import text

        try:
            with index.engine.connect() as c:
                c.execute(text("SELECT 1"))
            result.append(True)
        except Exception as e:
            log.warning("readiness: the index: %s", e)
            result.append(False)

    t0 = time.monotonic()
    t = threading.Thread(target=probe, name="readyz-index", daemon=True)
    t.start()
    t.join(slow_s)
    if t.is_alive() or not result:
        log.warning("readiness: the index didn't answer within %.1fs", slow_s)
        return False
    return result[0] and time.monotonic() - t0 <= slow_s


def audit_ok(daemon: Any) -> bool:
    """With the audit log on: its sink is installed and can write its directory (and this
    month's file, if there is one)."""
    config = getattr(daemon, "config", None)
    if config is None or not config.audit.enabled:
        return True
    from jigworks import audit
    from jigworks.audit.chain import file_name
    from jigworks.audit.sink import FileSink
    from jigworks.util.timefmt import iso

    sink = audit.current()
    if not isinstance(sink, FileSink):
        return False  # on, but nothing installed: every required event would be refused
    d = sink.dir
    if d.is_dir():
        if not os.access(d, os.W_OK | os.X_OK):
            return False
        month = d / file_name(iso())
        return not month.exists() or os.access(month, os.W_OK)
    # not made yet: its parent must let the sink make it
    parent = d.parent
    return parent.is_dir() and os.access(parent, os.W_OK | os.X_OK)
