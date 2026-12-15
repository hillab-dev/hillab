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

from jigworks.service import ops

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


class _IndexProbe:
    """``SELECT 1`` on one index, one at a time: callers meanwhile wait for the probe in flight,
    and its result serves for ``CACHE_S`` after it ends. A hung database holds one thread, not
    one per request."""

    def __init__(self, index: Any):
        self.index = index
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.started = 0.0
        self.result: bool | None = None
        self.at = float("-inf")  # when the last probe ended

    def _run(self, slow_s: float) -> None:
        from sqlalchemy import text

        t0 = time.monotonic()
        try:
            with self.index.engine.connect() as c:
                c.execute(text("SELECT 1"))
            ok = True
        except Exception as e:
            log.warning("readiness: the index: %s", e)
            ok = False
        with self.lock:
            self.at = time.monotonic()
            self.result = ok and self.at - t0 <= slow_s
            self.thread = None

    def check(self, slow_s: float, cache_s: float) -> bool:
        with self.lock:
            now = time.monotonic()
            if self.thread is None:
                if self.result is not None and now - self.at <= cache_s:
                    return self.result
                self.started = now
                self.thread = threading.Thread(
                    target=self._run, args=(slow_s,), name="readyz-index", daemon=True
                )
                self.thread.start()
            t, started = self.thread, self.started
        t.join(max(0.0, started + slow_s - time.monotonic()))
        with self.lock:
            if self.thread is t:  # still running: hung or slow
                log.warning("readiness: the index didn't answer within %.1fs", slow_s)
                return False
            return bool(self.result)


CACHE_S = 1.0
_probes_lock = threading.Lock()


def index_ok(daemon: Any, slow_s: float = INDEX_SLOW_S, cache_s: float = CACHE_S) -> bool:
    """``SELECT 1`` answered within ``slow_s``. Run on its own thread, so a hung database
    makes the check fail in time instead of hanging the probe; one probe at a time per index,
    its result reused for ``cache_s`` (``_IndexProbe``)."""
    index = getattr(daemon, "index", None)
    if index is None:
        return False
    with _probes_lock:
        probe = getattr(daemon, "_readyz_probe", None)
        if probe is None or probe.index is not index:
            probe = _IndexProbe(index)
            daemon._readyz_probe = probe
    return probe.check(slow_s, cache_s)


def audit_ok(daemon: Any) -> bool:
    """With the audit log on: its sink is installed and can write its directory (and this
    month's file, if there is one)."""
    config = getattr(daemon, "config", None)
    if config is None or not config.audit.enabled:
        return True
    from jigworks.service import audit
    from jigworks.service.audit.chain import file_name
    from jigworks.service.audit.sink import FileSink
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
