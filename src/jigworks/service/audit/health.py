"""The audit log's readiness check (``/readyz``'s ``audit`` code)."""

from __future__ import annotations

import os
from typing import Any


def audit_ok(daemon: Any) -> bool:
    """With the audit log on: its sink is installed and can write its directory (and this
    month's file, if there is one)."""
    config = getattr(daemon, "config", None)
    if config is None or not config.audit.enabled:
        return True
    from jigworks import audit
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
