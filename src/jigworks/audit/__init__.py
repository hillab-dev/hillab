"""The audit log (decision 0016, section 6): who did what, as append-only JSONL with a hash
chain, indexed in the daemon's database.

Code anywhere calls ``emit(kind, actor=..., ...)``. A module-level sink receives it: the daemon
installs the real one at start; the default writes nothing, so library use and tests are
unaffected. ``capture()`` collects events in tests.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from jigworks.audit.events import FORBIDDEN_KEYS, KINDS
from jigworks.auth.principal import SYSTEM, Actor, Principal

__all__ = [
    "SYSTEM",
    "AuditUnavailable",
    "MemorySink",
    "NullSink",
    "Subject",
    "capture",
    "emit",
    "install",
]

Outcome = Literal["ok", "refused", "error"]


class AuditUnavailable(Exception):
    """A required event couldn't be written: the action must not be taken (API: 503)."""


@dataclass(frozen=True)
class Subject:
    kind: str  # run, job, station, lease, token, secret, person, session
    id: str


class Sink(Protocol):
    def write(self, event: dict[str, Any], required: bool) -> None: ...


class NullSink:
    def write(self, event: dict[str, Any], required: bool) -> None:
        return None


class MemorySink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def write(self, event: dict[str, Any], required: bool) -> None:
        self.events.append(event)


_sink: Sink = NullSink()
_strict = False  # under capture(): unknown kinds and forbidden keys raise
_lock = threading.Lock()


def install(sink: Sink) -> None:
    """Make ``sink`` receive every event (the daemon at start; offline CLI commands)."""
    global _sink
    _sink = sink


def actor_json(actor: Principal | Actor) -> dict[str, Any]:
    return {"kind": actor.kind, "id": actor.id, "name": actor.name}


def emit(
    kind: str,
    *,
    actor: Principal | Actor,
    subject: Subject | None = None,
    lab: str | None = None,
    project: str | None = None,
    outcome: Outcome = "ok",
    **details: Any,
) -> None:
    """Record an event. Raises AuditUnavailable if a required one can't be written."""
    if kind not in KINDS:
        if _strict:
            raise ValueError(f"unknown audit event kind {kind!r}")
        return
    bad = FORBIDDEN_KEYS & details.keys()
    if bad:
        if _strict:
            raise ValueError(f"audit details may not carry {sorted(bad)}")
        details = {k: v for k, v in details.items() if k not in bad}
    event = {
        "kind": kind,
        "actor": actor_json(actor),
        "subject": {"kind": subject.kind, "id": subject.id} if subject else None,
        "lab": lab,
        "project": project,
        "outcome": outcome,
        "details": details,
    }
    _sink.write(event, KINDS[kind] == "required")


@contextmanager
def capture() -> Iterator[list[dict[str, Any]]]:
    """Collect the events emitted inside the block (tests); strict about kinds and keys."""
    global _sink, _strict
    with _lock:
        old, old_strict = _sink, _strict
        sink = MemorySink()
        _sink, _strict = sink, True
    try:
        yield sink.events
    finally:
        with _lock:
            _sink, _strict = old, old_strict
