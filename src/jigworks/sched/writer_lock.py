"""The index's single writer (the daemon): a file lock, or on PostgreSQL a session advisory lock checked on its own connection (decision 0017, section 2.5)."""

from __future__ import annotations

import fcntl
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from jigworks.home import Home
from jigworks.util.timefmt import parse_duration

log = logging.getLogger("jigworks.daemon")


class WriterBusy(Exception):
    pass


class StoreMismatch(WriterBusy):
    """The index belongs to another results tree (decision 0017, section 2.4)."""


class RebuildUnfinished(WriterBusy):
    """The index has ``meta.rebuilding``: a rebuild stopped half way (decision 0017, 2.8)."""


REBUILD_UNFINISHED = "a rebuild of the index didn't finish: run `jigworks index rebuild`"


class StoreUnavailable(WriterBusy):
    """The database didn't answer within ``store.connect_wait``."""


MISMATCH = (
    "this index belongs to another results tree: rebuild it or point JIGWORKS_INDEX_URL elsewhere"
)


# The session advisory lock the writer holds on PostgreSQL ("jiwr" in ASCII), with the hash of
# the schema as its second key: one writer per database (decision 0017, section 2.5).
WRITER_LOCK_KEY = 0x6A697772


# the daemon checks that lock this often, on a connection with TCP keepalives; a session lock
# needs a session of its own: PgBouncer in transaction mode can't keep one
LOCK_CHECK_S = 30.0


PG_KEEPALIVES = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}


LOCK_HELD = (
    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() "
    "AND granted AND objsubid = 2 AND classid::bigint = :k"
)


class WriterLock:
    """Exactly one writer to the index per home: the daemon or a daemon-less ``jigworks run``.

    On PostgreSQL also one per database: a session advisory lock on a connection of its own,
    held until ``release``, so a restored and an old coordinator can't both write one database.
    The daemon waits up to ``store.connect_wait`` for the database (``connect_wait``; None: the
    home's config for the daemon, no wait for commands). Unless ``check_store`` is False
    (``index rebuild``), an index of another results tree is refused (``StoreMismatch``); one
    with no store id yet takes this home's."""

    def __init__(self, home: Home, *, connect_wait: float | None = None):
        self.home = home
        self.path = home.root / "writer.lock"
        self.fd: int | None = None
        self.connect_wait = connect_wait
        self._db: Any = None  # the connection holding the advisory lock
        self._engine: Any = None
        self.lost: str | None = None  # why the database lock was lost (the daemon then stops)
        self._watch_stop = threading.Event()
        self._watcher: threading.Thread | None = None

    def acquire(self, who: str, *, check_store: bool = True) -> WriterLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            holder = os.read(fd, 200).decode(errors="replace").strip()
            os.close(fd)
            raise WriterBusy(
                f"another Jigworks process is writing to this home ({holder or 'unknown'})"
            ) from None
        os.ftruncate(fd, 0)
        os.write(fd, f"{who} pid {os.getpid()}".encode())
        self.fd = fd
        try:
            try:
                location = self.home.index_location
            except ValueError as e:
                raise WriterBusy(str(e)) from None
            from jigworks.records.index import is_db_url

            if is_db_url(location) and str(location).startswith("postgresql"):
                self._lock_database(str(location), who)
            if check_store:
                self._check_store(location)
        except BaseException:
            self.release()
            raise
        return self

    def _wait_s(self, who: str) -> float:
        if self.connect_wait is not None:
            return self.connect_wait
        if who != "daemon":
            return 0.0
        try:
            return parse_duration(self.home.config().store.connect_wait)
        except Exception:
            return 60.0

    def _lock_database(self, url: str, who: str) -> None:
        from sqlalchemy import create_engine, text
        from sqlalchemy.exc import OperationalError
        from sqlalchemy.pool import NullPool

        # TCP keepalives: a dead server or a cut link is noticed in about a minute, not hours
        engine = create_engine(url, poolclass=NullPool, connect_args=PG_KEEPALIVES)
        deadline = time.monotonic() + self._wait_s(who)
        while True:
            try:
                conn = engine.connect()
                break
            except OperationalError as e:
                left = deadline - time.monotonic()
                if left <= 0:
                    engine.dispose()
                    raise StoreUnavailable(
                        f"can't reach the database: {str(e).splitlines()[0]}"
                    ) from None
                log.warning("waiting for the database (%.0fs left): %s", left, e)
                time.sleep(min(2.0, left))
        got = conn.execute(
            text("SELECT pg_try_advisory_lock(:k, hashtext(coalesce(current_schema(), '')))"),
            {"k": WRITER_LOCK_KEY},
        ).scalar()
        conn.commit()  # a session lock: it outlives the transaction
        if not got:
            conn.close()
            engine.dispose()
            raise WriterBusy("another coordinator writes to this database")
        self._db, self._engine = conn, engine

    def check(self) -> str | None:
        """Why the database's writer lock is gone (its connection dropped, or the session lock
        not held any more), or None. Nothing to check without one (SQLite)."""
        from sqlalchemy import text

        db = self._db
        if db is None:
            return None
        try:
            held = db.execute(text(LOCK_HELD), {"k": WRITER_LOCK_KEY}).scalar()
            db.commit()
        except Exception as e:
            return f"the writer's database connection is gone: {str(e).splitlines()[0]}"
        if not held:
            return "the writer's advisory lock on the database is no longer held"
        return None

    def watch(self, stop: threading.Event, interval: float = LOCK_CHECK_S) -> None:
        """Check the database lock every ``interval``; if it's lost, log it loudly, set
        ``lost`` and ``stop`` (the daemon stops and exits non-zero: systemd restarts it, and it
        takes the lock again or refuses). Nothing to watch without a database lock."""
        if self._db is None or self._watcher is not None:
            return

        def loop() -> None:
            while not self._watch_stop.wait(interval):
                why = self.check()
                if why is not None:
                    self.lost = why
                    log.critical("%s: stopping, another coordinator may write now", why)
                    stop.set()
                    return

        self._watch_stop.clear()
        self._watcher = threading.Thread(target=loop, name="writer-lock", daemon=True)
        self._watcher.start()

    def _check_store(self, location: Path | str) -> None:
        """Refuse an index of another results tree; give one with none this home's id."""
        from sqlalchemy import create_engine
        from sqlalchemy.pool import NullPool

        from jigworks import store

        if self._db is not None:
            store.claim_index(self._db, self.home.ensure_store_id())
            self._db.commit()
            return
        from jigworks.records.index import is_db_url

        if not is_db_url(location) and not Path(location).exists():
            return  # a fresh index: the daemon's start gives it this home's id
        url = str(location) if is_db_url(location) else f"sqlite:///{location}"
        engine = create_engine(url, poolclass=NullPool)
        try:
            with engine.begin() as conn:
                store.claim_index(conn, self.home.ensure_store_id())
        finally:
            engine.dispose()

    def release(self) -> None:
        self._watch_stop.set()
        if self._watcher is not None and self._watcher is not threading.current_thread():
            self._watcher.join(timeout=10)
        self._watcher = None
        if self._db is not None:
            try:
                self._db.close()  # the session ends: its advisory lock goes with it
            except Exception as e:
                log.warning("closing the writer's database connection: %s", e)
            self._db = None
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None
