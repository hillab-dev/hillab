"""The index over ``results/`` (SQLite, or PostgreSQL): runs, jobs, attempts, measurements,
diagnoses and cases. Its tables are in ``schema.py``, records are written by ``ingest.py``, the
history queries are in ``queries.py`` and the rebuild in ``rebuild.py``. The scheduler's state
(the queue, leases, station state) is on the same database, in ``sched/state.py``.

All access goes through this module (SQLAlchemy Core) so the backend can become PostgreSQL
without touching the rest of HIL Lab. The index is rebuildable from the results tree; records
and attachments stay in files.
"""

from __future__ import annotations

import logging
import os
import stat
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import (
    and_,
    create_engine,
    delete,
    event,
    func,
    insert,
    select,
    true,
)
from sqlalchemy.engine import Engine as SAEngine

from hillab.records import queries
from hillab.records.ingest import ingest_record, upsert_run
from hillab.records.models import RunRecord, TestRecord
from hillab.records.schema import (
    artifact_t,
    attempt_t,
    case_group_t,
    case_t,
    diagnosis_t,
    job_t,
    measurement_t,
    meta_t,
    repo_in,
    run_t,
    station_event_t,
    station_t,
)

# The schema's versions and how an older index is brought up to date: records/migrations.py.


log = logging.getLogger("hillab.index")


SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


def private_file(path: Path) -> None:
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

    ``path`` is a SQLite file (the default, in the HIL Lab home), ``":memory:"``, or a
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
        read): an older index is refused (``IndexTooOld``), as a daemon of the older HIL Lab
        may still be using it; a fresh one is still made."""
        self.path = path
        self.rebuild_skipped: list[str] = []  # what Index.rebuild couldn't read
        if is_db_url(path):
            self.engine: SAEngine = _db_engine(str(path), pool_size, max_overflow)
        else:
            if str(path) != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                private_file(Path(path))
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
                    private_file(Path(path))

        self._lock = threading.RLock()
        from hillab.records import migrations

        if migrate:
            migrations.migrate(self.engine)
        else:
            migrations.require_current(self.engine)

    # ------------------------------------------------------------------ runs & records
    def upsert_run(self, run: RunRecord) -> None:
        with self._lock, self.engine.begin() as c:
            upsert_run(c, run)

    def ingest_record(self, rec: TestRecord, commit: str | None = None) -> None:
        with self._lock, self.engine.begin() as c:
            ingest_record(c, rec, commit)

    def runs(
        self, limit: int = 50, repos: Iterable[str | None] | None = None
    ) -> list[dict[str, Any]]:
        """The newest runs; ``repos``: only these repos' (a policy project's, decision 0017
        section 4.11; None in it: runs with no repo)."""
        q = select(run_t).order_by(run_t.c.id.desc()).limit(limit)
        if repos is not None:
            q = q.where(repo_in(run_t.c.repo, repos))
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

    def open_imports(self) -> list[str]:
        """Imported runs not closed yet (``hillab import junit``), oldest first."""
        q = (
            select(run_t.c.id)
            .where(run_t.c.trigger == "import", run_t.c.outcome == "running")
            .order_by(run_t.c.id)
        )
        with self.engine.connect() as c:
            return list(c.execute(q).scalars())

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

    def artifact_sizes(
        self,
        build_id: str,
        target: str,
        limit: int = 50,
        repos: Iterable[str | None] | None = None,
    ) -> list[dict[str, Any]]:
        """ROM/RAM per run for one build target, oldest first. ``repos``: those repos' runs
        only (None in it: runs with no repo); None: every run."""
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
                    true() if repos is None else repo_in(run_t.c.repo, repos),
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

    def recent_attempts(
        self, limit: int = 2000, repos: Iterable[str | None] | None = None
    ) -> list[dict[str, Any]]:
        """The newest attempts (by run), with their job's kind, for the timeline. ``repos``:
        those repos' runs only; None: every run."""
        q = (
            select(attempt_t, job_t.c.kind, job_t.c.variant_kind, job_t.c.build_id)
            .select_from(attempt_t.outerjoin(job_t, job_t.c.id == attempt_t.c.job_id))
            .where(attempt_t.c.started_at.is_not(None))
            .order_by(attempt_t.c.run_id.desc(), attempt_t.c.job_id, attempt_t.c.n)
            .limit(limit)
        )
        if repos is not None:
            q = q.where(
                attempt_t.c.run_id.in_(select(run_t.c.id).where(repo_in(run_t.c.repo, repos)))
            )
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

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
        """See ``queries.history_jobs``."""
        return queries.history_jobs(
            self,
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
            per_series=per_series,
            limit=limit,
        )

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
        """See ``queries.history_runs``."""
        return queries.history_runs(
            self,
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
        )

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
        """See ``queries.attempts_between``."""
        return queries.attempts_between(
            self,
            since_iso,
            until_iso,
            lanes=lanes,
            visible_repos=visible_repos,
            visible_stations=visible_stations,
            repos=repos,
            lab=lab,
            station=station,
            run_ids=run_ids,
            limit=limit,
        )

    def station_events_between(
        self,
        since_iso: str,
        until_iso: str,
        *,
        stations: Iterable[str] | None = None,
        lab: str | None = None,
    ) -> list[dict[str, Any]]:
        """See ``queries.station_events_between``."""
        return queries.station_events_between(
            self, since_iso, until_iso, stations=stations, lab=lab
        )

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
        plugin_dirs: dict[str, Path] | None = None,
        store_id: str | None = None,
    ) -> Index:
        """See ``rebuild_mod.rebuild``."""
        from hillab.records import rebuild as rebuild_mod

        return rebuild_mod.rebuild(
            cls, path, results_root, plugin_dirs=plugin_dirs, store_id=store_id
        )
