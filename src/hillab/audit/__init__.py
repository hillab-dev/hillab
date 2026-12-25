"""The audit log (decision 0016, section 6): who did what, as append-only JSONL with a hash
chain, indexed in the daemon's database.

Code anywhere calls ``emit(kind, actor=..., ...)``. A module-level sink receives it: the daemon
installs the real one at start; the default writes nothing, so library use and tests are
unaffected. ``capture()`` collects events in tests.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from hillab.audit.events import FORBIDDEN_KEYS, KINDS
from hillab.principal import SYSTEM, Actor, Principal

__all__ = [
    "SYSTEM",
    "AuditUnavailable",
    "MemorySink",
    "NullSink",
    "Subject",
    "capture",
    "current",
    "emit",
    "event",
    "install",
    "installed",
    "refused",
]

log = logging.getLogger("hillab.audit")

Outcome = Literal["ok", "refused", "error"]


class AuditUnavailable(Exception):
    """A required event couldn't be written: the action must not be taken (API: 503)."""


@dataclass(frozen=True)
class Subject:
    kind: str  # run, job, station, equipment, lease, token, secret, person, session, grant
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


def current() -> Sink:
    """The installed sink."""
    return _sink


@contextmanager
def installed(sink: Sink) -> Iterator[Sink]:
    """``sink`` for the block, then the one before (offline CLI commands, tests)."""
    global _sink
    with _lock:
        old = _sink
        _sink = sink
    try:
        yield sink
    finally:
        with _lock:
            if _sink is sink:
                _sink = old


def uninstall(sink: Sink) -> None:
    """Back to writing nothing, if ``sink`` is still the installed one (a daemon stopping)."""
    global _sink
    with _lock:
        if _sink is sink:
            _sink = NullSink()


def actor_json(actor: Principal | Actor) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": actor.kind, "id": actor.id, "name": actor.name}
    if isinstance(actor, Principal) and actor.kind == "person" and actor.token is not None:
        # a personal token: the person, and which of their tokens it was
        out["with_token"] = {"id": actor.token.id, "name": actor.token.name}
    return out


def forbidden_keys(value: Any) -> set[str]:
    """Forbidden keys anywhere in ``value`` (nested dicts and lists included)."""
    found: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and k.lower() in FORBIDDEN_KEYS:
                found.add(k)
            found |= forbidden_keys(v)
    elif isinstance(value, list | tuple | set | frozenset):
        for v in value:
            found |= forbidden_keys(v)
    return found


def scrub(value: Any) -> Any:
    """``value`` without forbidden keys, at any depth."""
    if isinstance(value, dict):
        return {
            k: scrub(v)
            for k, v in value.items()
            if not (isinstance(k, str) and k.lower() in FORBIDDEN_KEYS)
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [scrub(v) for v in value]
    return value


def event(
    kind: str,
    *,
    actor: Principal | Actor,
    subject: Subject | None = None,
    lab: str | None = None,
    project: str | None = None,
    outcome: Outcome = "ok",
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """An event's fields, as a sink receives them (forbidden keys removed)."""
    return {
        "kind": kind,
        "actor": actor_json(actor),
        "subject": {"kind": subject.kind, "id": subject.id} if subject else None,
        "lab": lab,
        "project": project,
        "outcome": outcome,
        "details": scrub(details or {}),
    }


def emit(
    kind: str,
    *,
    actor: Principal | Actor,
    subject: Subject | None = None,
    lab: str | None = None,
    labs: Iterable[str | None] | None = None,
    project: str | None = None,
    outcome: Outcome = "ok",
    **details: Any,
) -> None:
    """Record an event. Raises AuditUnavailable if a required one can't be written.

    ``labs``: an event about several labs (a run's override or approval). It's one event, not
    one per lab (one decision, recorded once, fail-closed once): ``lab`` is the first of them
    unless given, and a ``labs`` detail lists them all when there's more than one; the index
    makes it readable by an admin of any of them."""
    if labs is not None:
        clean = sorted({x for x in labs if x})
        if lab is None and clean:
            lab = clean[0]
        if len(clean) > 1:
            details["labs"] = clean
    if kind not in KINDS:
        if _strict:
            raise ValueError(f"unknown audit event kind {kind!r}")
        return
    bad = forbidden_keys(details)
    if bad and _strict:
        raise ValueError(f"audit details may not carry {sorted(bad)}")
    e = event(
        kind,
        actor=actor,
        subject=subject,
        lab=lab,
        project=project,
        outcome=outcome,
        details=details,
    )
    _sink.write(e, KINDS[kind] == "required")


def refused(
    kind: str,
    *,
    actor: Principal | Actor,
    subject: Subject | None,
    project: str | None,
    reason: str,
    labs: Iterable[str | None] | None = None,
) -> None:
    """A refused attempt at a required action (an approval, an override): the same kind,
    ``outcome: refused``. The refusal stands even if it can't be recorded."""
    try:
        emit(
            kind,
            actor=actor,
            subject=subject,
            labs=labs,
            project=project,
            outcome="refused",
            reason=reason,
        )
    except AuditUnavailable as e:
        log.warning("audit %s (refused): %s", kind, e)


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
