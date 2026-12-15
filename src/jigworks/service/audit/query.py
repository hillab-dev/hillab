"""Filters for reading the audit log: ``jigworks audit`` and ``GET /audit`` (decision 0016,
section 6.3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from jigworks.util.timefmt import iso, parse_duration

MAX_LIMIT = 1000


@dataclass
class Filters:
    since: str | None = None  # ISO UTC, inclusive
    until: str | None = None  # ISO UTC, exclusive
    kind: str | None = None  # exact, or a glob with * (secret.*)
    actor: str | None = None  # a name or an id
    run: str | None = None
    station: str | None = None
    lab: str | None = None
    project: str | None = None
    outcome: str | None = None

    def params(self) -> dict[str, str]:
        """As query parameters (the CLI asking the daemon)."""
        return {k: v for k, v in vars(self).items() if v is not None}


def parse_time(value: str | None, now: datetime | None = None) -> str | None:
    """``7d``, ``12h``, ``30m`` (that long ago) or an ISO time, as the log's ISO UTC form."""
    if value is None or not value.strip():
        return None
    text = value.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            ago = parse_duration(text)
        except ValueError:
            raise ValueError(f"not a time or a duration: {value!r} (7d, 12h, 2026-12-01)") from None
        return iso((now or datetime.now(UTC)) - timedelta(seconds=ago))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return iso(dt.astimezone(UTC))


def run_of(rec: dict[str, Any]) -> str | None:
    """The run an event is about: its subject, or a ``run`` detail."""
    subject = rec.get("subject") or {}
    if subject.get("kind") == "run":
        return subject.get("id")
    run = (rec.get("details") or {}).get("run")
    return run if isinstance(run, str) else None


def station_of(rec: dict[str, Any]) -> str | None:
    """The station an event is about: its subject, or a ``station`` detail."""
    subject = rec.get("subject") or {}
    if subject.get("kind") == "station":
        return subject.get("id")
    details = rec.get("details") or {}
    st = details.get("station")
    if isinstance(st, str):
        return st
    many = details.get("stations")
    if isinstance(many, list) and many and isinstance(many[0], str):
        return many[0]
    return None


def like(pattern: str) -> str:
    """A glob with ``*`` as a SQL LIKE pattern (escape ``\\``)."""
    out = pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return out.replace("*", "%")
