"""Versioned, forward-only migrations of the index (decision 0017, section 2.3).

Each step brings the index from version ``n - 1`` to ``n``. ``migrate`` runs the missing steps
in order under a lock (PostgreSQL: a transaction-scoped advisory lock; SQLite: ``BEGIN
IMMEDIATE``), then creates the tables that are new (the index's, the audit log's and sessions':
every table on the index's engine), then records the version. A reader of a current index takes
no lock and writes nothing; an index written by a newer HIL Lab is refused. Commands that only
read don't migrate (``require_current``): an older index is refused, since a daemon of the
older HIL Lab may still be running on it.

Steps are idempotent (a column or index that exists is left alone), so a step interrupted with
its transaction is simply run again.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import delete, insert, select, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Connection, Engine

# The advisory lock migrations hold on PostgreSQL ("jigw" in ASCII), with the hash of the schema
# as its second key: one migrator of an index at a time.
LOCK_KEY = 0x6A696777


class IndexTooNew(RuntimeError):
    """The index's stored schema version is newer than this HIL Lab knows."""


class IndexTooOld(RuntimeError):
    """A command that only reads found an index older than this HIL Lab: it doesn't migrate
    it (a daemon of the older HIL Lab may still be using it)."""


TOO_OLD = (
    "the index is older than this HIL Lab: restart the daemon (or run `hillab index "
    "rebuild`) to upgrade it"
)


def _add_column(conn: Connection, table: str, column: str, sql_type: str) -> None:
    have = sa_inspect(conn)
    if not have.has_table(table):
        return  # created whole, with the column, by create_all after the steps
    if column not in {c["name"] for c in have.get_columns(table)}:
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))


def _m2_attempt_emulated(conn: Connection, dialect: str) -> None:
    """``attempt.emulated`` (decision 0009)."""
    _add_column(conn, "attempt", "emulated", "BOOLEAN")


def _m3_fair_share_and_history(conn: Connection, dialect: str) -> None:
    """``queue.project`` (fair share), and every index declared on existing tables (history's
    among them). ``meta.store_id`` needs no schema: it's a row of ``meta``."""
    _add_column(conn, "queue", "project", "VARCHAR")
    have = sa_inspect(conn)
    for md in _metadatas():
        for t in md.sorted_tables:
            if not have.has_table(t.name):
                continue
            for ix in t.indexes:
                ix.create(conn, checkfirst=True)


def _m4_flaky(conn: Connection, dialect: str) -> None:
    """``run.dirty``, ``job.retried_pass``, ``job.flaky_cases``, ``job.muted``, ``diagnosis.scope`` and the
    case-path index (decision 0024). Rows from before keep NULLs: read as clean, not retried,
    not muted, and a scope from the code."""
    _add_column(conn, "run", "dirty", "BOOLEAN")
    _add_column(conn, "job", "retried_pass", "BOOLEAN")
    _add_column(conn, "job", "flaky_cases", "TEXT")
    _add_column(conn, "job", "muted", "VARCHAR")
    _add_column(conn, "diagnosis", "scope", "VARCHAR")
    from hillab.records.schema import case_t

    if sa_inspect(conn).has_table(case_t.name):
        for ix in case_t.indexes:
            ix.create(conn, checkfirst=True)


def _m5_ci_url(conn: Connection, dialect: str) -> None:
    """``run.ci_url``: the CI job a submitted run came from. Rows from before have none."""
    _add_column(conn, "run", "ci_url", "TEXT")


def _m6_station_event_cause(conn: Connection, dialect: str) -> None:
    """``station_event.cause`` and ``station_event.agent``: why a station changed state when
    its agent, not its board, was the reason. Rows from before have none."""
    _add_column(conn, "station_event", "cause", "VARCHAR")
    _add_column(conn, "station_event", "agent", "VARCHAR")


def _m7_groups_missing(conn: Connection, dialect: str) -> None:
    """``groups_missing`` and ``hosted_domain`` of login's ``session`` and ``person`` (decision
    0043, section 7). Rows from before have none: their providers sent the groups they had."""
    for table in ("session", "person"):
        _add_column(conn, table, "groups_missing", "TEXT")
        _add_column(conn, table, "hosted_domain", "VARCHAR")


def _m8_station_drains(conn: Connection, dialect: str) -> None:
    """``station.drains``: who asked for a station to be drained, and why, kept over a restart.
    Rows from before have none."""
    _add_column(conn, "station", "drains", "TEXT")


MIGRATIONS: list[tuple[int, str, Callable[[Connection, str], None]]] = [
    (2, "attempt.emulated", _m2_attempt_emulated),
    (3, "queue.project; history's indexes; meta.store_id", _m3_fair_share_and_history),
    (
        4,
        "run.dirty; job.retried_pass, flaky_cases, muted; diagnosis.scope; case-path index",
        _m4_flaky,
    ),
    (5, "run.ci_url", _m5_ci_url),
    (6, "station_event.cause, agent", _m6_station_event_cause),
    (7, "session and person: groups_missing, hosted_domain", _m7_groups_missing),
    (8, "station.drains", _m8_station_drains),
]
CURRENT = MIGRATIONS[-1][0]


def _metadatas() -> list[Any]:
    """Every table on the index's engine: the index's own, then installed plug-ins' (the audit
    log's, auth's sessions)."""
    from hillab import plugins
    from hillab.records.schema import metadata

    return [metadata, *plugins.metadata()]


def _read_version(conn: Connection) -> int | None:
    """The stored version: None if the index has none of its tables (fresh), 1 if it has tables
    but no version (older than versions)."""
    from hillab.records.schema import meta_t, metadata

    have = sa_inspect(conn)
    if have.has_table(meta_t.name):
        v = conn.execute(select(meta_t.c.value).where(meta_t.c.key == "schema_version")).scalar()
        if v is not None:
            return int(v)
    if any(have.has_table(t.name) for t in metadata.sorted_tables):
        return 1
    return None


def schema_version(engine: Engine) -> int | None:
    """The index's stored schema version (1 for tables with none recorded); None if empty."""
    with engine.connect() as conn:
        return _read_version(conn)


def _too_new(stored: int) -> IndexTooNew:
    return IndexTooNew(
        f"this index is at schema version {stored}, but this HIL Lab knows up to {CURRENT}: "
        "this index was written by a newer HIL Lab; upgrade, or rebuild it "
        "(hillab index rebuild)"
    )


def _is_current(conn: Connection) -> bool:
    """At :data:`CURRENT`, with every table there: nothing to do. Only reads."""
    stored = _read_version(conn)
    if stored is not None and stored > CURRENT:
        raise _too_new(stored)
    if stored != CURRENT:
        return False
    have = set(sa_inspect(conn).get_table_names())
    return all(t.name in have for md in _metadatas() for t in md.sorted_tables)


@contextmanager
def _locked(engine: Engine) -> Iterator[Connection]:
    """One transaction, with every other migrator of this index kept out until it ends."""
    if engine.dialect.name == "sqlite":
        with engine.connect() as conn:
            # pysqlite starts no transaction before DDL itself: take the write lock up front
            # (another migrator waits here, up to the connection's busy timeout)
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.rollback()
                raise
            conn.commit()
        return
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            conn.execute(
                text("SELECT pg_advisory_xact_lock(:k, hashtext(coalesce(current_schema(), '')))"),
                {"k": LOCK_KEY},
            )
        yield conn


def require_current(engine: Engine) -> int:
    """For readers: an index at :data:`CURRENT` is used as it is, an older one refused
    (:class:`IndexTooOld`), a newer one too (:class:`IndexTooNew`). One with none of its
    tables (fresh) is made, as :func:`migrate` would."""
    with engine.connect() as conn:
        stored = _read_version(conn)
    if stored is None:
        return migrate(engine)
    if stored > CURRENT:
        raise _too_new(stored)
    if stored < CURRENT:
        raise IndexTooOld(TOO_OLD)
    return CURRENT


def migrate(engine: Engine) -> int:
    """Bring the index to :data:`CURRENT`; returns the version it's at. Raises
    :class:`IndexTooNew` for an index a newer HIL Lab wrote.

    A current index is only read (no lock, no write): readers never wait on a busy daemon.
    Otherwise the steps run under the lock; a second migrator waits for the first, then finds
    the index current and does nothing."""
    from hillab.records.schema import meta_t

    with engine.connect() as conn:
        if _is_current(conn):
            return CURRENT
    with _locked(engine) as conn:
        stored = _read_version(conn)  # again: another migrator may have run meanwhile
        if stored is not None and stored > CURRENT:
            raise _too_new(stored)
        if stored is not None:
            for n, _name, step in MIGRATIONS:
                if stored < n <= CURRENT:
                    step(conn, engine.dialect.name)
        for md in _metadatas():  # tables new since the stored version (all of them if fresh)
            md.create_all(conn)
        if stored != CURRENT:
            conn.execute(delete(meta_t).where(meta_t.c.key == "schema_version"))
            conn.execute(insert(meta_t).values(key="schema_version", value=str(CURRENT)))
    return CURRENT
