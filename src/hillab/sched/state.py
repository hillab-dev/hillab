"""The scheduler's state (decision 0020, section 6): the queue, leases, station state and the
poller's refs, on the index's database (``records/schema.py``)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import (
    and_,
    delete,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Connection

from hillab.records.index import Index
from hillab.records.schema import (
    attempt_t,
    lease_station_t,
    lease_t,
    poll_t,
    queue_t,
    run_t,
    station_event_t,
    station_t,
)
from hillab.util.ids import new_id
from hillab.util.timefmt import iso

log = logging.getLogger("hillab.index")


# Fair share's admission rank (decision 0017, section 1.5): a queued row (``run_id``,
# ``priority``, ``enqueued_at``, ``project``) to its sort key; the smallest is claimed.
AdmissionRank = Callable[[dict[str, Any]], tuple[Any, ...]]


HEARTBEAT_TIMEOUT_S = 60.0


class SchedState:
    """The scheduler's state in the index's database: the run queue, leases, each station's
    state and events, and the poller's last-seen refs. It shares the index's connection pool
    and lock."""

    def __init__(self, index: Index):
        self.index = index
        self.engine = index.engine
        self._lock = index._lock

    # ------------------------------------------------------------------ stations
    def station_states(self) -> dict[str, dict[str, Any]]:
        with self.engine.connect() as c:
            return {r.id: dict(r._mapping) for r in c.execute(select(station_t))}

    def forget_station(self, sid: str) -> bool:
        """Drop a station's state row (its events stay, as history): False if it had none."""
        with self._lock, self.engine.begin() as c:
            return c.execute(delete(station_t).where(station_t.c.id == sid)).rowcount > 0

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
            "drains": json.dumps(drains) if (drains := getattr(info, "drains", None)) else None,
            "updated_at": iso(),
        }
        with self._lock, self.engine.begin() as c:
            c.execute(delete(station_t).where(station_t.c.id == sid))
            c.execute(insert(station_t).values(**row))

    def station_event(
        self,
        sid: str,
        kind: str,
        job_id: str | None,
        detail: str,
        *,
        cause: str | None = None,
        agent: str | None = None,
    ) -> None:
        """``cause``: a link code when the station's agent, not the station, is why (see
        ``StationBook._set``); ``agent``: that agent."""
        with self._lock, self.engine.begin() as c:
            c.execute(
                insert(station_event_t).values(
                    station_id=sid,
                    at=iso(),
                    kind=kind,
                    job_id=job_id,
                    detail=detail,
                    cause=cause,
                    agent=agent,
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

    def queue_cancel(self, run_id: str) -> bool:
        """Take a run out of the queue if nothing has claimed it yet."""
        with self._lock, self.engine.begin() as c:
            return bool(
                c.execute(
                    update(queue_t)
                    .where(and_(queue_t.c.run_id == run_id, queue_t.c.state == "queued"))
                    .values(state="done")
                ).rowcount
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
