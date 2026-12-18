"""Where audit events go: the month's JSONL file (decision 0016, section 6.2). Stream A.

One ``write()`` with ``O_APPEND`` under an ``flock`` per event, so the daemon and a CLI command
never interleave. Required events that succeeded (``outcome: ok``) are fsynced, and raise
``AuditUnavailable`` if they can't be written; everything else (best-effort kinds, and refused
or failed attempts at required ones) logs a warning and counts a drop, and is rate-limited per
kind and actor; the excess becomes one ``audit.suppressed`` event. Events by the system actor
(logins that failed before anyone was known, webhook runs) are limited per originator: the
client address, run, job or station in their details, or else their subject (a run, a lease),
so one client can't silence others.

A line cut short by a crash (no newline at the end) is cut off before the next append, and that
is recorded as ``audit.chain_broken``: otherwise the next event would be glued onto it and lost.
If that append then fails, the fragment is put back, so it's never lost without a trace.

That is the ``files`` backend. Another is a class registered in the ``hillab.audit_sinks``
entry-point group under its ``backend`` name, made by ``cls.from_config(home, cfg)`` (``cfg``:
``config.yaml``'s ``audit``) and doing what :class:`AuditBackend` says. ``hillab audit
verify``, the audit tables and the mirror read the month files, so they see only what the
``files`` backend wrote.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from hillab.audit import SYSTEM, AuditUnavailable, NullSink, Sink, current, event
from hillab.home import AUDIT_SINKS
from hillab.service.audit.chain import encode, file_name, files, last_line, line_hash, locked
from hillab.util.ids import new_id
from hillab.util.registry import Registry
from hillab.util.timefmt import iso

if TYPE_CHECKING:
    from hillab.home import AuditConfig, Config, Home

log = logging.getLogger("hillab.audit")

WINDOW_S = 60.0
# details that say who's behind a system-actor event: its rate limit's key
ORIGINATORS = ("client_addr", "run", "job", "station")
# a system-actor kind's budget over all its originators, as a multiple of the per-key one: many
# originators (addresses, runs) mustn't fill the disk either
SYSTEM_FACTOR = 10

Key = tuple[str, str]  # (kind, actor id or the originator)


class AuditBackend(Protocol):
    """Where the daemon's audit events go. ``write(event, required)``: a required event that
    can't be kept raises ``AuditUnavailable`` (the action it records is refused); any other is
    best effort. ``dropped`` and ``suppressed`` (counts) and ``flush()`` are shown by
    ``/status`` when the sink has them."""

    backend: ClassVar[str]

    @classmethod
    def from_config(cls, home: Home, cfg: AuditConfig) -> Sink: ...

    def write(self, event: dict[str, Any], required: bool) -> None: ...


class FileSink:
    """Appends events to ``<home>/audit/audit-YYYY-MM.jsonl`` (dir 0700, files 0600)."""

    backend = "files"

    @classmethod
    def from_config(cls, home: Home, cfg: AuditConfig) -> FileSink:
        return cls(home.audit, rate_limit=cfg.rate_limit, keep_days=cfg.keep_days)

    def __init__(
        self,
        directory: Path,
        *,
        rate_limit: int = 20,
        keep_days: int = 400,
        clock: Callable[[], float] = time.time,
    ):
        self.dir = directory
        self.rate_limit = rate_limit
        self.keep_days = keep_days
        self.clock = clock
        self.dropped = 0  # best-effort events that couldn't be written
        self.suppressed = 0  # best-effort events over the rate limit
        self._lock = threading.RLock()
        self._window = clock()
        self._counts: dict[Key, int] = {}
        self._over: dict[Key, dict[str, Any]] = {}  # -> a count entry of audit.suppressed
        self._tail: tuple[str, int, str] | None = None  # (file, size, hash of its last line)
        self._prepared = False

    # ------------------------------------------------------------------ the Sink protocol
    def write(self, event: dict[str, Any], required: bool) -> None:
        with self._lock:
            self._roll_window()
            # only a successful required event is never dropped: a refusal is the attempt,
            # not the action, and whoever makes them can make them fast
            required = required and event.get("outcome", "ok") == "ok"
            if not required and self._limited(event):
                return
            self._write(event, required)

    def flush(self) -> None:
        """Write a due ``audit.suppressed`` event (the minute's over)."""
        with self._lock:
            self._roll_window()

    # ------------------------------------------------------------------ internals
    def _write(self, ev: dict[str, Any], required: bool) -> None:
        try:
            new_month = self._append(ev, fsync=required)
        except Exception as e:
            if required:
                raise AuditUnavailable(f"can't write the audit log in {self.dir}: {e}") from e
            self.dropped += 1
            log.warning("audit event %s dropped: %s", ev.get("kind"), e)
            return
        if new_month and self.keep_days:
            from hillab.service.audit.prune import prune

            try:
                prune(self.dir, self.keep_days, sink=self)
            except Exception as e:
                log.warning("pruning the audit log: %s", e)

    def _prepare(self) -> None:
        if not self._prepared:
            self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.dir, 0o700)
            self._prepared = True
        elif not self.dir.is_dir():
            self._prepared = False
            self._prepare()

    def _append(self, ev: dict[str, Any], fsync: bool) -> bool:
        """Append one line (two, if a cut-short line had to go first); True if it started a
        new month's file."""
        self._prepare()
        with locked(self.dir):
            now = datetime.now(UTC)
            at = iso(now)
            path = self.dir / file_name(at)
            new = not path.exists()
            fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                records = [ev]
                cut = _cut_fragment(fd)
                fragment = b""
                if cut is not None:
                    offset, fragment, digest = cut
                    n = len(fragment)
                    log.warning("audit log %s: cut an incomplete last line", path.name)
                    problem = (
                        f"{path.name}: an incomplete last line ({n} bytes) cut before appending"
                    )
                    broken = event(
                        "audit.chain_broken",
                        actor=SYSTEM,
                        details={
                            "problems": [problem],
                            "count": 1,
                            "file": path.name,
                            "offset": offset,
                            "bytes": n,
                            "sha256": digest,
                        },
                    )
                    records.insert(0, broken)
                prev = self._tail_hash()
                data = b""
                line = b""
                for r in records:
                    rec = {"v": 1, "id": new_id("audit"), "at": at, **r, "prev": prev}
                    line = encode(rec) + b"\n"
                    prev = line_hash(line)
                    data += line
                before = os.fstat(fd).st_size
                try:
                    n = os.write(fd, data)
                    if n != len(data):
                        raise OSError(f"short write ({n} of {len(data)} bytes)")
                    if fsync:
                        os.fsync(fd)
                except OSError:
                    # our own lines, cut short: take them back so the next one starts clean,
                    # and put back the fragment we cut (it's the only trace of what it was)
                    _restore(fd, before, fragment, path.name)
                    raise
            finally:
                os.close(fd)
            self._tail = (path.name, before + len(data), line_hash(line))
            return new and len(files(self.dir)) > 1

    def _tail_hash(self) -> str | None:
        """The hash of the newest line: this month's, or the last month's with a line."""
        for p in reversed(files(self.dir)):
            size = p.stat().st_size
            if size == 0:
                continue
            if self._tail is not None and self._tail[:2] == (p.name, size):
                return self._tail[2]
            raw = last_line(p)
            if raw is None:
                continue
            h = line_hash(raw)
            self._tail = (p.name, size, h)
            return h
        return None

    def _roll_window(self) -> None:
        now = self.clock()
        if now - self._window < WINDOW_S:
            return
        over, self._over = self._over, {}
        self._counts = {}
        self._window = now
        if over:
            counts = [entry for _, entry in sorted(over.items())]
            self._write(
                event(
                    "audit.suppressed",
                    actor=SYSTEM,
                    details={"per_minute": self.rate_limit, "counts": counts},
                ),
                False,
            )

    def _limited(self, ev: dict[str, Any]) -> bool:
        kind = str(ev.get("kind"))
        if kind.startswith("audit."):  # the log's own events: never limited
            return False
        actor = ev.get("actor") or {}
        actor_id = str(actor.get("id"))
        origin = _originator(ev) if actor.get("kind") == SYSTEM.kind else None
        keys: list[tuple[Key, int]] = [((kind, origin or actor_id), self.rate_limit)]
        if origin is not None:  # and the kind's budget over all originators
            keys.append(((kind, actor_id), self.rate_limit * SYSTEM_FACTOR))
        over = False
        for key, limit in keys:  # an event over its originator's limit doesn't use the total
            n = self._counts.get(key, 0) + 1
            self._counts[key] = n
            if n > limit:
                over = True
                break
        if not over:
            return False
        key = keys[0][0]
        if key not in self._over:
            entry: dict[str, Any] = {
                "kind": kind,
                "actor": actor_id,
                "name": str(actor.get("name")),
            }
            if origin is not None:
                entry["originator"] = origin
            self._over[key] = {**entry, "first": _key_fields(ev), "suppressed": 0}
        self._over[key]["suppressed"] += 1
        self.suppressed += 1
        return True


def _originator(ev: dict[str, Any]) -> str | None:
    """Who's behind a system-actor event, from its details (``client_addr=10.0.0.5``), or
    else its subject (``run=r_...``, ``lease=l_...``: a run refused as untrusted, a lease
    revoked), so one run's or lease's events can't use up the others' budget."""
    details = ev.get("details") or {}
    for name in ORIGINATORS:
        value = details.get(name)
        if value not in (None, ""):
            return f"{name}={value}"
    subject = ev.get("subject") or {}
    if subject.get("id") not in (None, ""):
        return f"{subject.get('kind')}={subject['id']}"
    return None


def _key_fields(ev: dict[str, Any]) -> dict[str, Any]:
    """What identifies a suppressed event: kept for the first one of each key."""
    details = ev.get("details") or {}
    out: dict[str, Any] = {
        k: ev[k] for k in ("subject", "lab", "project", "outcome") if ev.get(k) is not None
    }
    out.update({k: details[k] for k in (*ORIGINATORS, "reason") if details.get(k) is not None})
    return out


def _restore(fd: int, size: int, fragment: bytes, name: str) -> None:
    """After a failed append: the file back to ``size`` plus the ``fragment`` that was cut
    from its end before it (its content before the append)."""
    try:
        os.ftruncate(fd, size)
        if fragment:
            # the space it took was just freed; pwrite, as the fd's write position is the end
            done = 0
            while done < len(fragment):
                n = os.pwrite(fd, fragment[done:], size + done)
                if n <= 0:
                    raise OSError(f"short write ({done} of {len(fragment)} bytes)")
                done += n
    except OSError as e:
        log.error(
            "audit log %s: couldn't put back an incomplete last line (%d bytes): %s",
            name,
            len(fragment),
            e,
        )


def _cut_fragment(fd: int) -> tuple[int, bytes, str] | None:
    """If the file doesn't end in a newline (a write cut short by a crash), cut it back to
    its last one. Returns (where the fragment started, its bytes, its hash), or None."""
    size = os.fstat(fd).st_size
    if size == 0 or os.pread(fd, 1, size - 1) == b"\n":
        return None
    start = size
    keep = 0
    while start > 0:
        step = min(65536, start)
        start -= step
        chunk = os.pread(fd, step, start)
        nl = chunk.rfind(b"\n")
        if nl >= 0:
            keep = start + nl + 1
            break
    parts: list[bytes] = []
    pos = keep
    while pos < size:
        chunk = os.pread(fd, min(65536, size - pos), pos)
        if not chunk:
            break
        parts.append(chunk)
        pos += len(chunk)
    fragment = b"".join(parts)
    os.ftruncate(fd, keep)
    return keep, fragment, "sha256:" + hashlib.sha256(fragment).hexdigest()


sinks: Registry[type[AuditBackend]] = Registry(
    AUDIT_SINKS, "audit backend", attr="backend", needs=("from_config", "write")
)


def open_sink(home: Home, config: Config) -> Sink:
    """The daemon's sink (also offline CLI commands that change state)."""
    if not config.audit.enabled:
        return NullSink()
    return sinks.require(config.audit.backend).from_config(home, config.audit)


def status(home: Home) -> dict[str, Any]:
    """``/status``'s ``audit`` entry: the directory's size, drops and suppressions."""
    sink = current()
    size = 0
    for p in files(home.audit):
        with contextlib.suppress(OSError):
            size += p.stat().st_size
    enabled = isinstance(sink, (FileSink, *(c for _, c in sinks.items())))
    out: dict[str, Any] = {"enabled": enabled, "bytes": size}
    flush = getattr(sink, "flush", None)
    if enabled and callable(flush):
        flush()
    out.update(
        dropped=getattr(sink, "dropped", 0) if enabled else 0,
        suppressed=getattr(sink, "suppressed", 0) if enabled else 0,
    )
    return out


def offline(home: Home) -> Sink:
    """The sink for a CLI command that changes state with no daemon running."""
    try:
        config = home.config()
    except Exception:  # a broken config.yaml: still audit, with the defaults
        from hillab.home import Config

        config = Config()
    return open_sink(home, config)
