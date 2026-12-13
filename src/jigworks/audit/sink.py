"""Where audit events go: the month's JSONL file (decision 0016, section 6.2). Stream A.

One ``write()`` with ``O_APPEND`` under an ``flock`` per event, so the daemon and a CLI command
never interleave. Required events are fsynced, and raise ``AuditUnavailable`` if they can't be
written; best-effort ones log a warning and count a drop. Best-effort kinds are rate-limited
per kind and actor; the excess becomes one ``audit.suppressed`` event.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jigworks.audit import SYSTEM, AuditUnavailable, NullSink, Sink, current, event
from jigworks.audit.chain import encode, file_name, files, last_line, line_hash, locked
from jigworks.util.ids import new_id
from jigworks.util.timefmt import iso

if TYPE_CHECKING:
    from jigworks.home import Config, Home

log = logging.getLogger("jigworks.audit")

WINDOW_S = 60.0


class FileSink:
    """Appends events to ``<home>/audit/audit-YYYY-MM.jsonl`` (dir 0700, files 0600)."""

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
        self._counts: dict[tuple[str, str], int] = {}
        self._over: dict[tuple[str, str], tuple[str, int]] = {}  # -> (actor name, count)
        self._tail: tuple[str, int, str] | None = None  # (file, size, hash of its last line)
        self._prepared = False

    # ------------------------------------------------------------------ the Sink protocol
    def write(self, event: dict[str, Any], required: bool) -> None:
        with self._lock:
            self._roll_window()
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
            from jigworks.audit.prune import prune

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
        """Append one line; True if it started a new month's file."""
        self._prepare()
        with locked(self.dir):
            now = datetime.now(UTC)
            at = iso(now)
            path = self.dir / file_name(at)
            new = not path.exists()
            record = {"v": 1, "id": new_id("audit"), "at": at, **ev, "prev": self._tail_hash()}
            line = encode(record) + b"\n"
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                before = os.fstat(fd).st_size
                try:
                    n = os.write(fd, line)
                    if n != len(line):
                        raise OSError(f"short write ({n} of {len(line)} bytes)")
                    if fsync:
                        os.fsync(fd)
                except OSError:
                    # our own line, cut short: take it back so the next one starts clean
                    with contextlib.suppress(OSError):
                        os.ftruncate(fd, before)
                    raise
            finally:
                os.close(fd)
            self._tail = (path.name, before + len(line), line_hash(line))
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
            counts = [
                {"kind": kind, "actor": actor, "name": name, "suppressed": n}
                for (kind, actor), (name, n) in sorted(over.items())
            ]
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
        key = (kind, str(actor.get("id")))
        n = self._counts.get(key, 0) + 1
        self._counts[key] = n
        if n <= self.rate_limit:
            return False
        name, over = self._over.get(key, (str(actor.get("name")), 0))
        self._over[key] = (name, over + 1)
        self.suppressed += 1
        return True


def open_sink(home: Home, config: Config) -> Sink:
    """The daemon's sink (also offline CLI commands that change state)."""
    if not config.audit.enabled:
        return NullSink()
    return FileSink(
        home.audit, rate_limit=config.audit.rate_limit, keep_days=config.audit.keep_days
    )


def status(home: Home) -> dict[str, Any]:
    """``/status``'s ``audit`` entry: the directory's size, drops and suppressions."""
    sink = current()
    size = 0
    for p in files(home.audit):
        with contextlib.suppress(OSError):
            size += p.stat().st_size
    out: dict[str, Any] = {"enabled": isinstance(sink, FileSink), "bytes": size}
    if isinstance(sink, FileSink):
        sink.flush()
        out.update(dropped=sink.dropped, suppressed=sink.suppressed)
    else:
        out.update(dropped=0, suppressed=0)
    return out


def offline(home: Home) -> Sink:
    """The sink for a CLI command that changes state with no daemon running."""
    try:
        config = home.config()
    except Exception:  # a broken config.yaml: still audit, with the defaults
        from jigworks.home import Config

        config = Config()
    return open_sink(home, config)
