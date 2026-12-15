"""The SQLite index over ``results/``: runs, jobs, attempts, measurements, diagnoses, cases,
stations, leases and the run queue.

All access goes through this module (SQLAlchemy Core) so the backend can become PostgreSQL
without touching the rest of Jigworks. The index is rebuildable from the results tree; records
and attachments stay in files.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Boolean,
    Column,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    and_,
    case,
    create_engine,
    delete,
    event,
    false,
    func,
    insert,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy import (
    Index as SAIndex,
)
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine as SAEngine

from jigworks.records.models import CaseRecord, RunRecord, TestRecord
from jigworks.util.ids import new_id
from jigworks.util.timefmt import iso

# The schema's versions and how an older index is brought up to date: records/migrations.py.

# Fair share's admission rank (decision 0017, section 1.5): a queued row (``run_id``,
# ``priority``, ``enqueued_at``, ``project``) to its sort key; the smallest is claimed.
AdmissionRank = Callable[[dict[str, Any]], tuple[Any, ...]]

metadata = MetaData()

meta_t = Table("meta", metadata, Column("key", String, primary_key=True), Column("value", Text))

run_t = Table(
    "run",
    metadata,
    Column("id", String, primary_key=True),
    Column("project", String, index=True),
    Column("repo", String),
    Column("commit", String, index=True),
    Column("ref", String, index=True),
    Column("event", String),
    Column("trigger", String),
    Column("priority", String),
    Column("plan_hash", String),
    Column("outcome", String, index=True),
    Column("override", Text),
    Column("started_at", String, index=True),
    Column("finished_at", String),
    Column("baseline_run", String),
    SAIndex("ix_run_repo", "repo"),
)

job_t = Table(
    "job",
    metadata,
    Column("id", String, primary_key=True),
    Column("run_id", String, index=True),
    Column("key", String),
    Column("kind", String),
    Column("test_id", String, index=True),
    Column("build_id", String),
    Column("variant", String),
    Column("variant_kind", String),
    Column("target", String),
    Column("station_id", String, index=True),
    Column("artifact", String),
    Column("status", String),
    Column("flaky", Boolean),
    Column("marginal", Boolean),
    Column("attempts", Integer),
    Column("reason", Text),
    SAIndex("ix_job_history", "kind", "test_id", "variant", "target", "run_id"),
)

attempt_t = Table(
    "attempt",
    metadata,
    Column("job_id", String, primary_key=True),
    Column("n", Integer, primary_key=True),
    Column("run_id", String, index=True),
    Column("test_id", String, index=True),
    Column("variant", String),
    Column("target", String),
    Column("station_id", String, index=True),
    Column("dut_id", String),
    Column("artifact", String),
    Column("status", String),
    Column("flaky", Boolean),
    Column("started_at", String),
    Column("duration_ms", Integer),
    Column("emulated", Boolean),  # ran under emulation: its timing isn't native
    SAIndex("ix_attempt_started", "started_at"),
    SAIndex("ix_attempt_station_started", "station_id", "started_at"),
)

measurement_t = Table(
    "measurement",
    metadata,
    Column("job_id", String, index=True),
    Column("attempt", Integer),
    Column("run_id", String, index=True),
    Column("test_id", String, index=True),
    Column("target", String),
    Column("variant", String),
    Column("phase", String),
    Column("name", String, index=True),
    Column("value", Float),
    Column("text_value", Text),
    Column("unit", String),
    Column("display_unit", String),
    Column("outcome", String),
    Column("marginal", Boolean),
    SAIndex("ix_measurement_series", "test_id", "phase", "name", "run_id"),
)

diagnosis_t = Table(
    "diagnosis",
    metadata,
    Column("job_id", String, index=True),
    Column("attempt", Integer),
    Column("phase", String),
    Column("code", String, index=True),
    Column("kind", String),
    Column("message", Text),
)

artifact_t = Table(
    "artifact",
    metadata,
    Column("hash", String, primary_key=True),
    Column("build_id", String),
    Column("target", String),
    Column("commit", String),
    Column("rom_bytes", Integer),
    Column("ram_bytes", Integer),
)

case_t = Table(
    "case",
    metadata,
    Column("job_id", String, index=True),
    Column("attempt", Integer),
    Column("path", String),
    Column("status", String),
    Column("duration_ms", Integer),
    Column("message", Text),
)

case_group_t = Table(
    "case_group",
    metadata,
    Column("job_id", String, index=True),
    Column("attempt", Integer),
    Column("path", String),
    Column("passed", Integer),
    Column("failed", Integer),
    Column("broken", Integer),
    Column("skipped", Integer),
)

station_t = Table(
    "station",
    metadata,
    Column("id", String, primary_key=True),
    Column("state", String),
    Column("health", Float),
    Column("jobs_seen", Integer),
    Column("last_used", Float),
    Column("last_canary", Float),
    Column("canary_failures", Integer),
    Column("owner", String),
    Column("updated_at", String),
)

station_event_t = Table(
    "station_event",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("station_id", String, index=True),
    Column("at", String),
    Column("kind", String),
    Column("job_id", String),
    Column("detail", Text),
    SAIndex("ix_station_event_at", "station_id", "at"),
)

lease_t = Table(
    "lease",
    metadata,
    Column("id", String, primary_key=True),
    Column("job_id", String, index=True),
    Column("owner", String),
    Column("granted_at", Float),
    Column("expires_at", Float),
    Column("heartbeat_at", Float),
    Column("state", String, index=True),  # active | released | revoked
)

lease_station_t = Table(
    "lease_station",
    metadata,
    Column("lease_id", String, primary_key=True),
    Column("station_id", String, primary_key=True),
    Column("role", String),
)

queue_t = Table(
    "queue",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("priority", Integer, index=True),
    Column("enqueued_at", Float),
    Column("state", String, index=True),  # queued | running | done
    Column("request", Text),
    Column("project", String),  # the run's policy project, for fair share (schema 3)
)

poll_t = Table(
    "poll_state",
    metadata,
    Column("repo", String, primary_key=True),
    Column("ref", String, primary_key=True),
    Column("sha", String),
    Column("seen_at", String),
)

HEARTBEAT_TIMEOUT_S = 60.0

# station states a rebuild keeps from a station's history: taken out of service by a person or
# by health; any other state was a moment's (a lease, a reset) and comes back ready
KEPT_STATES = frozenset({"quarantined", "drained"})

log = logging.getLogger("jigworks.index")


SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


def _private(path: Path) -> None:
    """The SQLite file and its sidecars readable by the owner only (0600): the index holds
    the audit log's lines. Created so if missing; existing ones are fixed. SQLite gives the
    sidecars it creates later the database file's mode."""
    if not path.exists():
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    for p in (path, *(Path(str(path) + s) for s in SQLITE_SIDECARS)):
        try:
            if stat.S_IMODE(p.stat().st_mode) != 0o600:
                os.chmod(p, 0o600)
        except FileNotFoundError:
            continue


def _wal(cur: Any, wait_s: float = 30.0) -> None:
    """WAL mode. Switching to it needs the file to itself and SQLite answers "database is
    locked" at once, without its busy timeout, while other processes open it (two migrators
    of a new index): try again for a while."""
    import sqlite3

    deadline = time.monotonic() + wait_s
    delay = 0.01
    while True:
        try:
            if cur.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                cur.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or time.monotonic() > deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.5)


def is_db_url(path: Path | str) -> bool:
    """A SQLAlchemy URL (e.g. ``postgresql+psycopg://...``) rather than a SQLite file path."""
    return "://" in str(path)


# PostgreSQL's pool (decision 0017, section 2.6): the daemon's come from store.pool_size and
# store.max_overflow; a request waits up to POOL_TIMEOUT_S for a connection.
POOL_SIZE = 10
MAX_OVERFLOW = 20
POOL_TIMEOUT_S = 30


def _db_engine(url: str, pool_size: int, max_overflow: int) -> SAEngine:
    from sqlalchemy.engine import make_url

    if make_url(url).get_backend_name() == "postgresql":
        return create_engine(
            url,
            pool_pre_ping=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=POOL_TIMEOUT_S,
        )
    return create_engine(url, pool_pre_ping=True)


class Index:
    """The rebuildable index over the results tree.

    ``path`` is a SQLite file (the default, in the Jigworks home), ``":memory:"``, or a
    SQLAlchemy URL such as ``postgresql+psycopg://user@host/db``.
    """

    def __init__(
        self,
        path: Path | str,
        *,
        pool_size: int = POOL_SIZE,
        max_overflow: int = MAX_OVERFLOW,
        migrate: bool = True,
    ):
        """``migrate``: bring an older index up to date (writers). False (commands that only
        read): an older index is refused (``IndexTooOld``), as a daemon of the older Jigworks
        may still be using it; a fresh one is still made."""
        self.path = path
        self.rebuild_skipped: list[str] = []  # what Index.rebuild couldn't read
        if is_db_url(path):
            self.engine: SAEngine = _db_engine(str(path), pool_size, max_overflow)
        else:
            if str(path) != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                _private(Path(path))
            url = "sqlite://" if str(path) == ":memory:" else f"sqlite:///{path}"
            self.engine = create_engine(
                url, connect_args={"check_same_thread": False, "timeout": 30}
            )

            @event.listens_for(self.engine, "connect")
            def _pragmas(dbapi_conn: Any, _: Any) -> None:
                cur = dbapi_conn.cursor()
                _wal(cur)
                cur.execute("PRAGMA synchronous=NORMAL")
                cur.execute("PRAGMA foreign_keys=OFF")
                cur.close()
                if str(path) != ":memory:":
                    _private(Path(path))

        self._lock = threading.RLock()
        from jigworks.records import migrations

        if migrate:
            migrations.migrate(self.engine)
        else:
            migrations.require_current(self.engine)

    # ------------------------------------------------------------------ runs & records
    def upsert_run(self, run: RunRecord) -> None:
        with self._lock, self.engine.begin() as c:
            _upsert_run(c, run)

    def ingest_record(self, rec: TestRecord, commit: str | None = None) -> None:
        with self._lock, self.engine.begin() as c:
            _ingest_record(c, rec, commit)

    def runs(
        self, limit: int = 50, repos: Iterable[str | None] | None = None
    ) -> list[dict[str, Any]]:
        """The newest runs; ``repos``: only these repos' (a policy project's, decision 0017
        section 4.11; None in it: runs with no repo)."""
        q = select(run_t).order_by(run_t.c.id.desc()).limit(limit)
        if repos is not None:
            q = q.where(_repo_in(run_t.c.repo, repos))
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def jobs(self, run_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            return [
                dict(r._mapping) for r in c.execute(select(job_t).where(job_t.c.run_id == run_id))
            ]

    def job(self, job_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(job_t).where(job_t.c.id == job_id)).first()
            return dict(r._mapping) if r else None

    def awaiting_approval(self, commit_prefix: str | None = None) -> list[dict[str, Any]]:
        """Runs whose jobs wait for a maintainer's approval (newest first)."""
        q = select(run_t).where(run_t.c.outcome == "awaiting_approval")
        if commit_prefix:
            q = q.where(run_t.c.commit.like(f"{commit_prefix.lower()}%"))
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q.order_by(run_t.c.id.desc()))]

    def find_runs(
        self,
        *,
        project: str,
        ref: str | None = None,
        commit: str | None = None,
        completed: bool = True,
        before: str | None = None,
    ) -> list[dict[str, Any]]:
        q = select(run_t).where(run_t.c.project == project)
        if ref is not None:
            q = q.where(run_t.c.ref == ref)
        if commit is not None:
            q = q.where(run_t.c.commit == commit)
        if completed:
            q = q.where(run_t.c.outcome.in_(["passed", "failed", "incomplete"]))
        if before is not None:
            q = q.where(run_t.c.id < before)
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q.order_by(run_t.c.id.desc()))]

    def measurements(self, run_id: str, phase: str, name: str) -> list[dict[str, Any]]:
        q = select(measurement_t).where(
            and_(
                measurement_t.c.run_id == run_id,
                measurement_t.c.phase == phase,
                measurement_t.c.name == name,
            )
        )
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def measurement_series(
        self, test_id: str, phase: str, name: str, target: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        q = (
            select(
                measurement_t.c.run_id,
                measurement_t.c.target,
                measurement_t.c.value,
                measurement_t.c.display_unit,
                measurement_t.c.unit,
                run_t.c.commit,
                run_t.c.started_at,
                run_t.c.ref,
            )
            .join(run_t, run_t.c.id == measurement_t.c.run_id)
            .where(
                and_(
                    measurement_t.c.test_id == test_id,
                    measurement_t.c.phase == phase,
                    measurement_t.c.name == name,
                )
            )
            .order_by(measurement_t.c.run_id.desc())
            .limit(limit)
        )
        if target is not None:
            q = q.where(measurement_t.c.target == target)
        with self.engine.connect() as c:
            return list(reversed([dict(r._mapping) for r in c.execute(q)]))

    def attempts_for(
        self, test_id: str, variant: str | None, target: str | None, limit: int = 50
    ) -> list[dict[str, Any]]:
        q = select(attempt_t).where(attempt_t.c.test_id == test_id)
        q = (
            q.where(attempt_t.c.variant == variant)
            if variant is not None
            else q.where(attempt_t.c.variant.is_(None))
        )
        q = q.where(attempt_t.c.target == target) if target is not None else q
        with self.engine.connect() as c:
            return [
                dict(r._mapping)
                for r in c.execute(
                    q.order_by(attempt_t.c.run_id.desc(), attempt_t.c.n.desc()).limit(limit)
                )
            ]

    def job_history(
        self,
        test_id: str | None,
        variant: str | None,
        target: str | None,
        kind: str = "test",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Final job statuses for one history key, newest first, with run info."""
        q = (
            select(job_t, run_t.c.commit, run_t.c.ref, run_t.c.started_at, run_t.c.event)
            .join(run_t, run_t.c.id == job_t.c.run_id)
            .where(job_t.c.kind == kind)
            .order_by(job_t.c.run_id.desc())
            .limit(limit)
        )
        q = (
            q.where(job_t.c.test_id == test_id)
            if kind == "test"
            else q.where(job_t.c.build_id == test_id)
        )
        q = (
            q.where(job_t.c.variant == variant)
            if variant is not None
            else q.where(job_t.c.variant.is_(None))
        )
        q = (
            q.where(job_t.c.target == target)
            if target is not None
            else q.where(job_t.c.target.is_(None))
        )
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def history_keys(self) -> list[dict[str, Any]]:
        q = select(
            job_t.c.kind, job_t.c.test_id, job_t.c.build_id, job_t.c.variant, job_t.c.target
        ).distinct()
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def artifact_sizes(self, build_id: str, target: str, limit: int = 50) -> list[dict[str, Any]]:
        """ROM/RAM per run for one build target, oldest first."""
        q = (
            select(
                measurement_t.c.run_id,
                measurement_t.c.name,
                measurement_t.c.value,
                run_t.c.commit,
                run_t.c.ref,
                run_t.c.started_at,
            )
            .join(run_t, run_t.c.id == measurement_t.c.run_id)
            .join(job_t, job_t.c.id == measurement_t.c.job_id)
            .where(
                and_(
                    job_t.c.kind == "build",
                    job_t.c.build_id == build_id,
                    job_t.c.target == target,
                    measurement_t.c.phase == "build",
                    measurement_t.c.name.in_(["rom_bytes", "ram_bytes"]),
                    job_t.c.status == "passed",
                )
            )
            .order_by(measurement_t.c.run_id.desc())
            .limit(limit * 2)
        )
        rows: dict[str, dict[str, Any]] = {}
        with self.engine.connect() as c:
            for r in c.execute(q):
                d = rows.setdefault(
                    r.run_id,
                    {
                        "run_id": r.run_id,
                        "commit": r.commit,
                        "ref": r.ref,
                        "started_at": r.started_at,
                    },
                )
                d[r.name] = r.value
        return sorted(rows.values(), key=lambda d: d["run_id"])[-limit:]

    def diagnoses(self, job_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            return [
                dict(r._mapping)
                for r in c.execute(select(diagnosis_t).where(diagnosis_t.c.job_id == job_id))
            ]

    def failing_cases(self, job_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            return [
                dict(r._mapping) for r in c.execute(select(case_t).where(case_t.c.job_id == job_id))
            ]

    def attempts_of(self, job_ids: list[str]) -> list[dict[str, Any]]:
        """Every attempt of these jobs, with its diagnosis codes (``codes``)."""
        if not job_ids:
            return []
        with self.engine.connect() as c:
            rows = [
                dict(r._mapping)
                for r in c.execute(select(attempt_t).where(attempt_t.c.job_id.in_(job_ids)))
            ]
            codes: dict[tuple[str, int], list[str]] = {}
            for r in c.execute(
                select(diagnosis_t.c.job_id, diagnosis_t.c.attempt, diagnosis_t.c.code).where(
                    diagnosis_t.c.job_id.in_(job_ids)
                )
            ):
                codes.setdefault((r.job_id, r.attempt), []).append(r.code)
        for r in rows:
            r["codes"] = sorted(set(codes.get((r["job_id"], r["n"]), [])))
        return sorted(rows, key=lambda r: (r["job_id"], r["n"]))

    def measurements_of(self, job_ids: list[str]) -> list[dict[str, Any]]:
        """Every measurement of these jobs' attempts."""
        if not job_ids:
            return []
        q = select(measurement_t).where(measurement_t.c.job_id.in_(job_ids))
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def recent_attempts(self, limit: int = 2000) -> list[dict[str, Any]]:
        """The newest attempts (by run), with their job's kind, for the timeline."""
        q = (
            select(attempt_t, job_t.c.kind, job_t.c.variant_kind, job_t.c.build_id)
            .select_from(attempt_t.outerjoin(job_t, job_t.c.id == attempt_t.c.job_id))
            .where(attempt_t.c.started_at.is_not(None))
            .order_by(attempt_t.c.run_id.desc(), attempt_t.c.job_id, attempt_t.c.n)
            .limit(limit)
        )
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    # ------------------------------------------------------------------ stations
    def station_states(self) -> dict[str, dict[str, Any]]:
        with self.engine.connect() as c:
            return {r.id: dict(r._mapping) for r in c.execute(select(station_t))}

    def save_station(self, sid: str, info: Any) -> None:
        row = {
            "id": sid,
            "state": info.state,
            "health": info.health,
            "jobs_seen": info.jobs_seen,
            "last_used": info.last_used,
            "last_canary": info.last_canary,
            "canary_failures": info.canary_failures,
            "owner": info.owner,
            "updated_at": iso(),
        }
        with self._lock, self.engine.begin() as c:
            c.execute(delete(station_t).where(station_t.c.id == sid))
            c.execute(insert(station_t).values(**row))

    def station_event(self, sid: str, kind: str, job_id: str | None, detail: str) -> None:
        with self._lock, self.engine.begin() as c:
            c.execute(
                insert(station_event_t).values(
                    station_id=sid, at=iso(), kind=kind, job_id=job_id, detail=detail
                )
            )

    def station_events(self, sid: str, limit: int = 50) -> list[dict[str, Any]]:
        q = (
            select(station_event_t)
            .where(station_event_t.c.station_id == sid)
            .order_by(station_event_t.c.id.desc())
            .limit(limit)
        )
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    # ------------------------------------------------------------------ leases
    def grant_lease(self, job_id: str, station_ids: list[str], owner: str, ttl_s: float) -> str:
        lid = new_id("lease")
        now = time.time()
        with self._lock, self.engine.begin() as c:
            c.execute(
                insert(lease_t).values(
                    id=lid,
                    job_id=job_id,
                    owner=owner,
                    granted_at=now,
                    expires_at=now + ttl_s,
                    heartbeat_at=now,
                    state="active",
                )
            )
            c.execute(
                insert(lease_station_t),
                [{"lease_id": lid, "station_id": s, "role": "dut"} for s in station_ids],
            )
        return lid

    def heartbeat(self, lease_id: str) -> bool:
        """Refresh the lease; False if it was revoked or has expired."""
        now = time.time()
        with self._lock, self.engine.begin() as c:
            row = c.execute(select(lease_t).where(lease_t.c.id == lease_id)).first()
            if row is None or row.state != "active" or now > row.expires_at:
                return False
            c.execute(update(lease_t).where(lease_t.c.id == lease_id).values(heartbeat_at=now))
            return True

    def end_lease(self, lease_id: str) -> None:
        with self._lock, self.engine.begin() as c:
            c.execute(
                update(lease_t)
                .where(and_(lease_t.c.id == lease_id, lease_t.c.state == "active"))
                .values(state="released")
            )

    def revoke_stale_leases(
        self, now: float | None = None, timeout_s: float = HEARTBEAT_TIMEOUT_S
    ) -> list[str]:
        """Revoke active leases with no heartbeat for ``timeout_s`` or past their TTL."""
        now = now or time.time()
        with self._lock, self.engine.begin() as c:
            stale = (
                c.execute(
                    select(lease_t.c.id).where(
                        and_(
                            lease_t.c.state == "active",
                            (lease_t.c.heartbeat_at < now - timeout_s)
                            | (lease_t.c.expires_at < now),
                        )
                    )
                )
                .scalars()
                .all()
            )
            if stale:
                c.execute(update(lease_t).where(lease_t.c.id.in_(stale)).values(state="revoked"))
            return list(stale)

    def active_leases(self) -> list[dict[str, Any]]:
        q = (
            select(lease_t, lease_station_t.c.station_id)
            .join(lease_station_t, lease_station_t.c.lease_id == lease_t.c.id)
            .where(lease_t.c.state == "active")
        )
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def lease(self, lease_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(lease_t).where(lease_t.c.id == lease_id)).first()
            return dict(r._mapping) if r else None

    # ------------------------------------------------------------------ queue
    def enqueue(
        self, run_id: str, priority: int, request: dict[str, Any], project: str | None = None
    ) -> None:
        """Queue a run; ``project`` is its policy project (None: a local directory's), which
        fair share's admission counts by (stream F)."""
        with self._lock, self.engine.begin() as c:
            c.execute(
                insert(queue_t).values(
                    run_id=run_id,
                    priority=priority,
                    enqueued_at=time.time(),
                    state="queued",
                    request=json.dumps(request),
                    project=project,
                )
            )

    def claim_next(self, rank: AdmissionRank | None = None) -> tuple[str, dict[str, Any]] | None:
        """Highest priority first; FIFO within a priority class. With ``rank`` (fair share,
        decision 0017, section 1.5), the queued run of the top class with the smallest
        ``rank(row) + (enqueued_at,)`` instead. A run another process claimed between the pick
        and the claim isn't claimed again: the pick is made once more."""
        for _ in range(2):
            with self._lock, self.engine.begin() as c:
                row = self._pick_queued(c, rank)
                if row is None:
                    return None
                claimed = c.execute(
                    update(queue_t)
                    .where(and_(queue_t.c.run_id == row.run_id, queue_t.c.state == "queued"))
                    .values(state="running")
                ).rowcount
                if claimed:
                    return row.run_id, json.loads(row.request)
        return None

    @staticmethod
    def _pick_queued(c: Connection, rank: AdmissionRank | None) -> Any:
        if rank is None:
            return c.execute(
                select(queue_t)
                .where(queue_t.c.state == "queued")
                .order_by(queue_t.c.priority.desc(), queue_t.c.enqueued_at.asc())
                .limit(1)
            ).first()
        top = c.execute(
            select(func.max(queue_t.c.priority)).where(queue_t.c.state == "queued")
        ).scalar()
        rows = c.execute(
            select(queue_t).where(and_(queue_t.c.state == "queued", queue_t.c.priority == top))
        ).all()
        return min(
            rows,
            key=lambda r: (*rank(dict(r._mapping)), r.enqueued_at, r.run_id),
            default=None,
        )

    def queue_done(self, run_id: str) -> None:
        with self._lock, self.engine.begin() as c:
            c.execute(update(queue_t).where(queue_t.c.run_id == run_id).values(state="done"))

    def queue(self, states: tuple[str, ...] = ("queued", "running")) -> list[dict[str, Any]]:
        q = (
            select(queue_t)
            .where(queue_t.c.state.in_(states))
            .order_by(queue_t.c.priority.desc(), queue_t.c.enqueued_at.asc())
        )
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def station_usage(self, since_iso: str) -> list[dict[str, Any]]:
        """Attempts on a station started at or after ``since_iso``, for fair share's usage seed
        (decision 0017, section 1.7): ``station_id``, ``started_at``, ``duration_ms`` and the
        run's ``repo`` (its policy project is the config's to say: ``Config.project_of``)."""
        q = (
            select(
                attempt_t.c.station_id,
                attempt_t.c.started_at,
                attempt_t.c.duration_ms,
                run_t.c.repo,
            )
            .join(run_t, run_t.c.id == attempt_t.c.run_id)
            .where(
                and_(
                    attempt_t.c.station_id.is_not(None),
                    attempt_t.c.station_id != "",
                    attempt_t.c.started_at >= since_iso,
                )
            )
            .order_by(attempt_t.c.started_at)
        )
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def requeue_running(self) -> int:
        """After a daemon restart, runs left ``running`` go back to the queue."""
        with self._lock, self.engine.begin() as c:
            return c.execute(
                update(queue_t).where(queue_t.c.state == "running").values(state="queued")
            ).rowcount

    # ------------------------------------------------------------------ poller state
    def poll_seen(self, repo: str) -> dict[str, str]:
        with self.engine.connect() as c:
            return {r.ref: r.sha for r in c.execute(select(poll_t).where(poll_t.c.repo == repo))}

    def poll_set(self, repo: str, ref: str, sha: str) -> None:
        with self._lock, self.engine.begin() as c:
            c.execute(delete(poll_t).where(and_(poll_t.c.repo == repo, poll_t.c.ref == ref)))
            c.execute(insert(poll_t).values(repo=repo, ref=ref, sha=sha, seen_at=iso()))

    # ------------------------------------------------------------------ history (stream H)
    def distinct_repos(self) -> list[str]:
        """Every repo with a run in the index, sorted."""
        q = select(run_t.c.repo).where(run_t.c.repo.is_not(None)).distinct()
        with self.engine.connect() as c:
            return sorted(c.execute(q).scalars())

    def distinct_stations(self) -> list[str]:
        """Every station an attempt ran on or an event names, sorted (for a caller's scope)."""
        with self.engine.connect() as c:
            found = set(
                c.execute(
                    select(attempt_t.c.station_id)
                    .where(attempt_t.c.station_id.is_not(None))
                    .distinct()
                ).scalars()
            )
            found |= set(c.execute(select(station_event_t.c.station_id).distinct()).scalars())
            found |= set(c.execute(select(station_t.c.id)).scalars())
        return sorted(s for s in found if s)

    def _history_where(
        self,
        *,
        kind: str,
        test_id: str | None,
        plan: str | None,
        variant: str | None,
        target: str | None,
        repos: Iterable[str | None] | None,
        visible_repos: Iterable[str | None] | None,
        visible_stations: Iterable[str] | None,
        since: str | None,
        until: str | None,
        ref: str | None,
        event: str | None,
        lab: str | None,
        station: str | None,
        run_ids: Iterable[str] | None,
        failing: bool,
    ) -> list[Any]:
        ident = job_t.c.test_id if kind == "test" else job_t.c.build_id
        conds: list[Any] = [job_t.c.kind == kind]
        if test_id is not None:
            conds.append(ident == test_id)
        for col, value in (
            (run_t.c.project, plan),
            (job_t.c.variant, variant),
            (job_t.c.target, target),
            (run_t.c.ref, ref),
            (run_t.c.event, event),
            (job_t.c.station_id, station),
        ):
            if value is not None:
                conds.append(col == value)
        if repos is not None:
            conds.append(_repo_in(run_t.c.repo, repos))
        if visible_repos is not None and visible_stations is not None:
            conds.append(
                or_(
                    _repo_in(run_t.c.repo, visible_repos),
                    job_t.c.station_id.in_(sorted(set(visible_stations))),
                )
            )
        if since is not None:
            conds.append(run_t.c.started_at >= since)
        if until is not None:
            conds.append(run_t.c.started_at < until)
        if lab is not None:
            conds.append(job_t.c.station_id.startswith(f"{lab}/", autoescape=True))
        if run_ids is not None:
            conds.append(job_t.c.run_id.in_(sorted(set(run_ids))))
        if failing:
            conds.append(or_(job_t.c.status.is_(None), job_t.c.status != "passed"))
        return conds

    def history_jobs(
        self,
        *,
        kind: str = "test",
        test_id: str | None = None,
        plan: str | None = None,
        variant: str | None = None,
        target: str | None = None,
        repos: Iterable[str | None] | None = None,
        visible_repos: Iterable[str | None] | None = None,
        visible_stations: Iterable[str] | None = None,
        since: str | None = None,
        until: str | None = None,
        ref: str | None = None,
        event: str | None = None,
        lab: str | None = None,
        station: str | None = None,
        run_ids: Iterable[str] | None = None,
        failing: bool = False,
        per_series: int | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Final jobs with their runs for the per-test history (decision 0017, section 4),
        newest first. Each filter left None matches everything: ``test_id`` (a build's id for
        ``kind="build"``), ``plan`` (the run's plan name), ``variant``, ``target``; ``repos``
        (a project's repos; None in it: runs with no repo); ``since``/``until`` (ISO, on the
        run's start), ``ref``, ``event``, ``lab`` and ``station`` (the job's final station),
        ``run_ids``; ``failing``: jobs that didn't pass.

        Visibility: with ``visible_repos`` and ``visible_stations`` both given, a job is
        returned if its run's repo is among the first or its station among the second.

        ``per_series``: at most this many per (repo, test, variant, target), newest first.
        ``run_ids`` past 500: queried 500 at a time and merged (a soak's list).
        """
        ids = _long_ids(run_ids)
        if ids is not None:
            kw = _own_args(locals())
            got: list[dict[str, Any]] = []
            for chunk in ids:
                got += self.history_jobs(**{**kw, "run_ids": chunk})
            got.sort(key=lambda j: (j["run_id"], j["id"]), reverse=True)
            if per_series is not None:
                ident = "test_id" if kind == "test" else "build_id"
                seen: Counter[tuple[Any, ...]] = Counter()
                kept = []
                for j in got:
                    key = (j["repo"], j[ident], j["variant"], j["target"])
                    seen[key] += 1
                    if seen[key] <= per_series:
                        kept.append(j)
                got = kept
            return got[:limit] if limit is not None else got
        conds = self._history_where(
            kind=kind,
            test_id=test_id,
            plan=plan,
            variant=variant,
            target=target,
            repos=repos,
            visible_repos=visible_repos,
            visible_stations=visible_stations,
            since=since,
            until=until,
            ref=ref,
            event=event,
            lab=lab,
            station=station,
            run_ids=run_ids,
            failing=failing,
        )
        cols = [
            *job_t.c,
            run_t.c.repo,
            run_t.c.project.label("plan"),
            run_t.c.commit,
            run_t.c.ref,
            run_t.c.event,
            run_t.c.started_at,
            run_t.c.outcome.label("run_outcome"),
        ]
        joined = job_t.join(run_t, run_t.c.id == job_t.c.run_id)
        if per_series is None:
            q = select(*cols).select_from(joined).where(*conds).order_by(job_t.c.run_id.desc())
        else:
            ident = job_t.c.test_id if kind == "test" else job_t.c.build_id
            rn = (
                func.row_number()
                .over(
                    partition_by=(run_t.c.repo, ident, job_t.c.variant, job_t.c.target),
                    order_by=(job_t.c.run_id.desc(), job_t.c.id.desc()),
                )
                .label("series_rank")
            )
            inner = select(*cols, rn).select_from(joined).where(*conds).subquery()
            q = (
                select(*(inner.c[c.name] for c in cols))
                .where(inner.c.series_rank <= per_series)
                .order_by(inner.c.run_id.desc())
            )
        if limit is not None:
            q = q.limit(limit)
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def history_runs(
        self,
        *,
        kind: str = "test",
        test_id: str | None = None,
        plan: str | None = None,
        variant: str | None = None,
        target: str | None = None,
        repos: Iterable[str | None] | None = None,
        visible_repos: Iterable[str | None] | None = None,
        visible_stations: Iterable[str] | None = None,
        since: str | None = None,
        until: str | None = None,
        ref: str | None = None,
        event: str | None = None,
        lab: str | None = None,
        station: str | None = None,
        run_ids: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        """The runs ``history_jobs`` would draw its jobs from (same filters, no limit): id,
        repo and outcome, newest first. For the run tally of a summary; the window (or the
        run ids) bounds it."""
        ids = _long_ids(run_ids)
        if ids is not None:
            kw = _own_args(locals())
            found: dict[str, dict[str, Any]] = {}
            for chunk in ids:
                for r in self.history_runs(**{**kw, "run_ids": chunk}):
                    found[r["id"]] = r
            return [found[k] for k in sorted(found, reverse=True)]
        conds = self._history_where(
            kind=kind,
            test_id=test_id,
            plan=plan,
            variant=variant,
            target=target,
            repos=repos,
            visible_repos=visible_repos,
            visible_stations=visible_stations,
            since=since,
            until=until,
            ref=ref,
            event=event,
            lab=lab,
            station=station,
            run_ids=run_ids,
            failing=False,
        )
        q = (
            select(run_t.c.id, run_t.c.repo, run_t.c.outcome, run_t.c.started_at)
            .select_from(job_t.join(run_t, run_t.c.id == job_t.c.run_id))
            .where(*conds)
            .distinct()
            .order_by(run_t.c.id.desc())
        )
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def attempts_between(
        self,
        since_iso: str,
        until_iso: str,
        *,
        lanes: Iterable[str] | None = None,
        visible_repos: Iterable[str | None] | None = None,
        visible_stations: Iterable[str] | None = None,
        repos: Iterable[str | None] | None = None,
        lab: str | None = None,
        station: str | None = None,
        run_ids: Iterable[str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Attempts started in ``[since_iso, until_iso)``, newest first, for the timeline: each
        with its job's kind, variant kind and build, its run's repo and plan, and ``visible``.

        Scope: ``lanes`` (None: all) are the stations the caller sees; an attempt on another
        station isn't returned, nor one on no station (a build, host or emulated job) unless
        its job is visible. ``visible``: its run's repo is in ``visible_repos`` or its job's
        (final) station in ``visible_stations`` (both None: every attempt is visible). Filters: ``repos`` (a
        project's), ``lab``, ``station``, ``run_ids``; ``repos`` and ``run_ids`` return only
        visible attempts (a redacted bar never answers "which runs are these"). ``run_ids``
        past 500: queried 500 at a time and merged."""
        ids = _long_ids(run_ids)
        if ids is not None:
            kw = _own_args(locals())
            got: list[dict[str, Any]] = []
            for chunk in ids:
                got += self.attempts_between(**{**kw, "run_ids": chunk})
            got.sort(key=lambda a: (a["job_id"], a["n"]))
            got.sort(key=lambda a: a["started_at"], reverse=True)
            return got[:limit] if limit is not None else got
        visible_named = visible_repos is not None and visible_stations is not None
        # through a lab, by the job's (final) station, as the run routes and history judge it:
        # a job is whole on every lane or redacted on every lane
        seen: Any = (
            or_(
                _repo_in(run_t.c.repo, visible_repos or ()),
                job_t.c.station_id.in_(sorted(set(visible_stations or ()))),
            )
            if visible_named
            else None
        )
        visible_col = (
            case((seen, True), else_=False) if seen is not None else literal(True, Boolean)
        ).label("visible")
        conds: list[Any] = [
            attempt_t.c.started_at.is_not(None),
            attempt_t.c.started_at >= since_iso,
            attempt_t.c.started_at < until_iso,
        ]
        if lanes is not None:
            on_station = attempt_t.c.station_id.in_(sorted(set(lanes)))
            off_station = attempt_t.c.station_id.is_(None)
            if seen is not None:
                off_station = and_(off_station, seen)
            conds.append(or_(on_station, off_station))
        elif seen is not None:
            conds.append(or_(attempt_t.c.station_id.is_not(None), seen))
        # a filter naming runs (a project's, some ids) keeps only attempts the caller sees:
        # applied to redacted ones it would label them, and their lanes
        named: list[Any] = []
        if repos is not None:
            named.append(_repo_in(run_t.c.repo, repos))
        if run_ids is not None:
            named.append(attempt_t.c.run_id.in_(sorted(set(run_ids))))
        if named:
            conds.append(and_(*named, seen) if seen is not None else and_(*named))
        if lab is not None:
            conds.append(attempt_t.c.station_id.startswith(f"{lab}/", autoescape=True))
        if station is not None:
            conds.append(attempt_t.c.station_id == station)
        q = (
            select(
                attempt_t,
                job_t.c.kind,
                job_t.c.variant_kind,
                job_t.c.build_id,
                job_t.c.test_id.label("job_test_id"),
                run_t.c.repo,
                run_t.c.project.label("plan"),
                visible_col,
            )
            .select_from(
                attempt_t.outerjoin(job_t, job_t.c.id == attempt_t.c.job_id).outerjoin(
                    run_t, run_t.c.id == attempt_t.c.run_id
                )
            )
            .where(*conds)
            .order_by(attempt_t.c.started_at.desc(), attempt_t.c.job_id, attempt_t.c.n)
        )
        if limit is not None:
            q = q.limit(limit)
        with self.engine.connect() as c:
            rows = [dict(r._mapping) for r in c.execute(q)]
        for r in rows:
            r["visible"] = bool(r["visible"])
        return rows

    def station_events_between(
        self,
        since_iso: str,
        until_iso: str,
        *,
        stations: Iterable[str] | None = None,
        lab: str | None = None,
    ) -> list[dict[str, Any]]:
        """Station events in ``[since_iso, until_iso)``, for the timeline's bands, oldest first;
        and for each station the events in force at ``since_iso``: its last state change before
        it, and its last ``hold``, ``hold_end``, ``restore`` or ``known_good`` before it if that
        came later.
        ``stations`` (None: all) and ``lab`` narrow them."""
        conds: list[Any] = []
        if stations is not None:
            conds.append(station_event_t.c.station_id.in_(sorted(set(stations))))
        if lab is not None:
            conds.append(station_event_t.c.station_id.startswith(f"{lab}/", autoescape=True))
        ev = station_event_t
        before = [*conds, ev.c.at < since_iso]
        last_change = (
            select(func.max(ev.c.id))
            .where(*before, ev.c.kind.like("%->%"))
            .group_by(ev.c.station_id)
        )
        last_hold = (
            select(func.max(ev.c.id))
            .where(*before, ev.c.kind.in_(["hold", "hold_end", "restore", "known_good"]))
            .group_by(ev.c.station_id)
        )
        with self.engine.connect() as c:
            prior_ids = set(c.execute(last_change).scalars()) | set(c.execute(last_hold).scalars())
            rows = [
                dict(r._mapping)
                for r in c.execute(
                    select(ev).where(*conds, ev.c.at >= since_iso, ev.c.at < until_iso)
                )
            ]
            if prior_ids:
                rows += [
                    dict(r._mapping)
                    for r in c.execute(select(ev).where(ev.c.id.in_(sorted(prior_ids))))
                ]
        by_station: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_station.setdefault(r["station_id"], []).append(r)
        out: list[dict[str, Any]] = []
        for sid in sorted(by_station):
            evs = sorted(by_station[sid], key=lambda r: (r["at"], r["id"]))
            # a hold event older than the station's last state change before the window
            # isn't in force any more
            changes = [r for r in evs if r["at"] < since_iso and "->" in r["kind"]]
            if changes:
                cut = (changes[-1]["at"], changes[-1]["id"])
                evs = [r for r in evs if r["at"] >= since_iso or (r["at"], r["id"]) >= cut]
            out += evs
        return out

    # ------------------------------------------------------------------ store (stream S)
    def store_id(self) -> str | None:
        """The results tree this index belongs to (``meta.store_id``; decision 0017, section
        2.4); None if not recorded yet."""
        with self.engine.connect() as c:
            return c.execute(select(meta_t.c.value).where(meta_t.c.key == "store_id")).scalar()

    def set_store_id(self, value: str) -> None:
        with self._lock, self.engine.begin() as c:
            c.execute(delete(meta_t).where(meta_t.c.key == "store_id"))
            c.execute(insert(meta_t).values(key="store_id", value=value))

    # ------------------------------------------------------------------ maintenance
    def counts(self) -> dict[str, int]:
        out = {}
        with self.engine.connect() as c:
            for t in (
                run_t,
                job_t,
                attempt_t,
                measurement_t,
                diagnosis_t,
                case_t,
                case_group_t,
                artifact_t,
                station_event_t,
            ):
                out[t.name] = c.execute(select(func.count()).select_from(t)).scalar_one()
        return out

    @classmethod
    def rebuild(
        cls,
        path: Path | str,
        results_root: Path,
        *,
        audit_dir: Path | None = None,
        store_id: str | None = None,
    ) -> Index:
        """Recreate the index from the results tree (records are the source of truth;
        decision 0017, sections 2.7-2.8). Its own tables are dropped and refilled, one
        transaction per run; each station's state comes from the last entry of its history
        (quarantined and drained stay so, others are ready; health starts over). A run.json or
        record that can't be read is skipped (``rebuild_skipped``). Sessions are kept unless
        the index belonged to another results tree; the audit tables are always cleared, and
        refilled from ``audit_dir`` (default: the home's ``audit/`` beside ``results/``) if it
        exists. The index then belongs to ``store_id`` (default: ``results/.store-id``).
        ``meta.rebuilding`` is written before anything is dropped and removed last: an index
        with it was left half built, and writers refuse it (``store.claim_index``).

        The caller holds the writer lock; the queue, leases and poll state start empty, so runs
        left queued or running need ``store.settle_unfinished``."""
        from jigworks.records.writer import ResultsTree
        from jigworks.service.auth.sessions import session_t

        if store_id is None:
            sid_file = results_root / ".store-id"
            store_id = sid_file.read_text().strip() if sid_file.exists() else None
        previous = _drop(path)
        idx = cls(path)
        if previous is not None and previous != store_id:
            with idx._lock, idx.engine.begin() as c:  # another results tree's logins
                c.execute(delete(session_t))
        tree = ResultsTree(results_root)
        for run_id in tree.run_ids():
            try:
                run = tree.read_run(run_id)
            except Exception as e:  # a damaged run.json: the rest of the tree still counts
                log.warning("rebuild: run %s skipped: %s", run_id, e)
                idx.rebuild_skipped.append(f"{run_id}/run.json: {e}")
                continue
            records = []
            for rp in tree.records(run_id):
                try:
                    records.append(tree.read_record(rp))
                except Exception as e:
                    log.warning("rebuild: record %s skipped: %s", rp, e)
                    idx.rebuild_skipped.append(f"{rp}: {e}")
            with idx._lock, idx.engine.begin() as c:
                _upsert_run(c, run)
                for rec in records:
                    _ingest_record(c, rec, run.commit)
        stations_dir = results_root / "stations"
        for f in sorted(stations_dir.glob("*/history.jsonl")) if stations_dir.is_dir() else []:
            sid = f.parent.name.replace("__", "/")
            events: list[dict[str, Any]] = []
            last: str | None = None
            for line in f.read_text().splitlines():
                if not line.strip():
                    continue
                try:
                    e = json.loads(line)
                    kind = e["kind"] if e.get("from") == e.get("to") else f"{e['kind']}->{e['to']}"
                    at = e["at"]
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue  # a line cut by a crash
                events.append(
                    {
                        "station_id": sid,
                        "at": at,
                        "kind": kind,
                        "job_id": e.get("job_id"),
                        "detail": e.get("detail", ""),
                    }
                )
                last = e.get("to") or last
            with idx._lock, idx.engine.begin() as c:
                if events:
                    c.execute(insert(station_event_t), events)
                c.execute(
                    insert(station_t).values(
                        id=sid,
                        state=last if last in KEPT_STATES else "ready",
                        health=0.0,
                        jobs_seen=0,
                        last_used=0.0,
                        last_canary=0.0,
                        canary_failures=0,
                        owner=None,
                        updated_at=iso(),
                    )
                )
        from jigworks.service.audit.store import store_for

        audit = audit_dir if audit_dir is not None else results_root.parent / "audit"
        store = store_for(idx.engine, audit)
        store.clear()  # always: rows of another home's log mustn't survive
        if audit.is_dir():
            for p in store.refill():
                log.warning("audit log: %s", p)
        if store_id:
            idx.set_store_id(store_id)
        with idx._lock, idx.engine.begin() as c:  # last: the index is whole
            c.execute(delete(meta_t).where(meta_t.c.key == REBUILDING))
        return idx


REBUILDING = "rebuilding"  # meta's row while a rebuild runs: an index with it is half built


def _drop(path: Path | str) -> str | None:
    """Start a rebuild: ``meta.rebuilding`` written first (committed), then the index's own
    tables gone but ``meta``, which keeps only that row (the audit log's and sessions' tables
    stay). Returns the store id the index had. A SQLite file that can't be opened is deleted
    instead."""
    from sqlalchemy.exc import DatabaseError
    from sqlalchemy.pool import NullPool

    if str(path) == ":memory:":
        return None
    sqlite = not is_db_url(path)
    if sqlite:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        _private(Path(path))
        url = f"sqlite:///{path}"
    else:
        url = str(path)
    engine = create_engine(
        url, poolclass=NullPool, **({"connect_args": {"timeout": 30}} if sqlite else {})
    )
    try:
        try:
            with engine.begin() as c:
                meta_t.create(c, checkfirst=True)
                previous = c.execute(
                    select(meta_t.c.value).where(meta_t.c.key == "store_id")
                ).scalar()
                c.execute(delete(meta_t).where(meta_t.c.key == REBUILDING))
                c.execute(insert(meta_t).values(key=REBUILDING, value=iso()))
        except DatabaseError as e:
            if not sqlite:
                raise
            log.warning("index %s: %s; deleting it", path, e)
            engine.dispose()
            for suffix in ("", *SQLITE_SIDECARS):
                Path(str(path) + suffix).unlink(missing_ok=True)
            return _drop(path)
        with engine.begin() as c:
            metadata.drop_all(c, tables=[t for t in metadata.sorted_tables if t is not meta_t])
            c.execute(delete(meta_t).where(meta_t.c.key != REBUILDING))
        return previous
    finally:
        engine.dispose()


def _upsert_run(c: Connection, run: RunRecord) -> None:
    row = {
        "id": run.run_id,
        "project": run.project,
        "repo": run.repo,
        "commit": run.commit,
        "ref": run.ref,
        "event": run.event,
        "trigger": run.trigger,
        "priority": run.priority,
        "plan_hash": run.plan_hash,
        "outcome": run.outcome,
        "override": json.dumps(run.override) if run.override else None,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "baseline_run": run.baseline_run,
    }
    c.execute(delete(run_t).where(run_t.c.id == run.run_id))
    c.execute(insert(run_t).values(**row))
    c.execute(delete(job_t).where(job_t.c.run_id == run.run_id))
    if run.jobs:
        c.execute(
            insert(job_t),
            [
                {
                    "id": j.job_id,
                    "run_id": run.run_id,
                    "key": j.key,
                    "kind": j.kind,
                    "test_id": j.test_id,
                    "build_id": j.build_id,
                    "variant": j.variant,
                    "variant_kind": j.variant_kind,
                    "target": j.target,
                    "station_id": j.station_id,
                    "artifact": j.artifact,
                    "status": j.status,
                    "flaky": j.flaky,
                    "marginal": j.marginal,
                    "attempts": j.attempts,
                    "reason": j.reason,
                }
                for j in run.jobs
            ],
        )


def _ingest_record(c: Connection, rec: TestRecord, commit: str | None) -> None:
    key = (rec.job_id, rec.attempt)
    test_id = rec.test_id
    for t in (attempt_t,):
        c.execute(delete(t).where(and_(t.c.job_id == key[0], t.c.n == key[1])))
    for t in (measurement_t, diagnosis_t, case_t, case_group_t):
        c.execute(delete(t).where(and_(t.c.job_id == key[0], t.c.attempt == key[1])))
    c.execute(
        insert(attempt_t).values(
            job_id=rec.job_id,
            n=rec.attempt,
            run_id=rec.run_id,
            test_id=test_id,
            variant=rec.variant,
            target=rec.target,
            station_id=rec.station_id,
            dut_id=rec.dut_id,
            artifact=rec.artifact,
            status=rec.status,
            flaky=rec.flaky,
            started_at=rec.started_at,
            duration_ms=rec.duration_ms,
            emulated=bool((rec.environment.get("place") or {}).get("emulated")),
        )
    )
    ms = []
    for p in rec.phases:
        for m in p.measurements:
            num = (
                m.value
                if isinstance(m.value, int | float) and not isinstance(m.value, bool)
                else None
            )
            ms.append(
                {
                    "job_id": rec.job_id,
                    "attempt": rec.attempt,
                    "run_id": rec.run_id,
                    "test_id": test_id,
                    "target": rec.target,
                    "variant": rec.variant,
                    "phase": p.name,
                    "name": m.name,
                    "value": num,
                    "text_value": None if num is not None or m.value is None else str(m.value),
                    "unit": m.unit,
                    "display_unit": m.display_unit,
                    "outcome": m.outcome,
                    "marginal": m.is_marginal,
                }
            )
    if ms:
        c.execute(insert(measurement_t), ms)
    if rec.diagnoses:
        c.execute(
            insert(diagnosis_t),
            [
                {
                    "job_id": rec.job_id,
                    "attempt": rec.attempt,
                    "phase": d.phase,
                    "code": d.code,
                    "kind": d.kind,
                    "message": d.message,
                }
                for d in rec.diagnoses
            ],
        )
    cases, groups = _flatten_cases(rec.cases)
    if cases:
        c.execute(
            insert(case_t),
            [{"job_id": rec.job_id, "attempt": rec.attempt, **x} for x in cases],
        )
    if groups:
        c.execute(
            insert(case_group_t),
            [{"job_id": rec.job_id, "attempt": rec.attempt, **g} for g in groups],
        )
    if rec.kind == "build" and rec.artifact:
        rom = rec.measurement("build", "rom_bytes")
        ram = rec.measurement("build", "ram_bytes")
        c.execute(delete(artifact_t).where(artifact_t.c.hash == rec.artifact))
        c.execute(
            insert(artifact_t).values(
                hash=rec.artifact,
                build_id=test_id.split("build:", 1)[-1],
                target=rec.target,
                commit=commit,
                rom_bytes=rom.value if rom else None,
                ram_bytes=ram.value if ram else None,
            )
        )


_IN_CHUNK = 500  # ids per IN (...) list: a soak's run list can pass the parameter limits


def _long_ids(ids: Iterable[str] | None) -> list[list[str]] | None:
    """``ids`` in chunks of 500 when there are more than that; else None (one query)."""
    if ids is None:
        return None
    unique = sorted(set(ids))
    if len(unique) <= _IN_CHUNK:
        return None
    return [unique[i : i + _IN_CHUNK] for i in range(0, len(unique), _IN_CHUNK)]


def _own_args(scope: dict[str, Any]) -> dict[str, Any]:
    """A query method's own arguments (its ``locals()`` at the start), to call it again."""
    return {k: v for k, v in scope.items() if k not in ("self", "ids")}


def _repo_in(col: Any, repos: Iterable[str | None]) -> Any:
    """``col IN repos``, with None in ``repos`` matching NULL (a run with no repo)."""
    wanted = set(repos)
    named = sorted(r for r in wanted if r is not None)
    conds: list[Any] = [col.in_(named)] if named else []
    if None in wanted:
        conds.append(col.is_(None))
    return or_(*conds) if conds else false()


def _flatten_cases(cases: list[CaseRecord]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Non-passing leaves, plus per-group counts (passing leaves stay in the record file)."""
    leaves: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []

    def walk(node: CaseRecord, prefix: str) -> dict[str, int]:
        path = f"{prefix}/{node.name}" if prefix else node.name
        if node.is_leaf:
            st = node.status or "skipped"
            if st != "passed":
                leaves.append(
                    {
                        "path": path,
                        "status": st,
                        "duration_ms": node.duration_ms,
                        "message": node.message,
                    }
                )
            return {"passed": 0, "failed": 0, "broken": 0, "skipped": 0, st: 1}
        counts = {"passed": 0, "failed": 0, "broken": 0, "skipped": 0}
        for ch in node.children:
            for k, v in walk(ch, path).items():
                counts[k] = counts.get(k, 0) + v
        groups.append({"path": path, **counts})
        return counts

    for c in cases:
        walk(c, "")
    return leaves, groups
