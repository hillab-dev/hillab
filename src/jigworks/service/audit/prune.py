"""Retention: whole months older than ``audit.keep_days`` are deleted, and that's audited
(decision 0016, section 6.2)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jigworks.service.audit import SYSTEM, Sink, current, event
from jigworks.service.audit.chain import files, last_line, line_hash, locked
from jigworks.util.timefmt import iso

if TYPE_CHECKING:
    from jigworks.service.audit.store import AuditStore

log = logging.getLogger("jigworks.service.audit")


def prune(
    directory: Path,
    keep_days: int,
    *,
    sink: Sink | None = None,
    store: AuditStore | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Delete month files whose last event is older than ``keep_days`` (0 keeps all), never the
    newest file, and their index rows; emit ``audit.pruned``. Returns the deleted names."""
    if keep_days <= 0:
        return []
    cutoff = iso((now or datetime.now(UTC)) - timedelta(days=keep_days))
    deleted: list[str] = []
    last: str | None = None
    with locked(directory):
        for path in files(directory)[:-1]:  # oldest first; the newest one always stays
            raw = last_line(path)
            at = _at(raw)
            if at is None or at >= cutoff:
                break  # months are in order: the rest are newer
            path.unlink()
            deleted.append(path.name)
            last = line_hash(raw) if raw is not None else last
    if not deleted:
        return []
    log.info("audit log: pruned %s (older than %d days)", ", ".join(deleted), keep_days)
    if store is not None:
        store.forget(deleted)
    ev = event(
        "audit.pruned",
        actor=SYSTEM,
        details={"files": deleted, "keep_days": keep_days, "last": last},
    )
    (sink or current()).write(ev, False)
    return deleted


def _at(raw: bytes | None) -> str | None:
    if raw is None:
        return None
    try:
        rec: Any = json.loads(raw)
    except ValueError:
        return None
    at = rec.get("at") if isinstance(rec, dict) else None
    return at if isinstance(at, str) else None
