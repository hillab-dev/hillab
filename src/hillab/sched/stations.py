"""Station book: state, health, use and ownership of every station the engine can lease.

State and events are persisted through the index when one is attached; without one they live in
memory for the duration of a run.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from hillab.records.models import LINK_CODES, TestRecord
from hillab.records.writer import ResultsTree
from hillab.station.inventory import Inventory
from hillab.station.lock import StationBusy, StationLock
from hillab.station.states import StationState, transition
from hillab.util.timefmt import iso

SCHEDULABLE = {"ready"}


class Ledger(Protocol):
    """Fair share's usage ledger, as the station book uses it (``service/fairshare.py``)."""

    enabled: bool

    def own(self, lab: str, project: str | None) -> bool: ...

    def share(self, lab: str, project: str | None) -> float: ...

    def start(self, sid: str, lab: str, project: str | None) -> None: ...

    def stop(self, sid: str) -> None: ...


FAIR = "(fair share)"


class EventSink(Protocol):
    """Where a station's events go besides its ``history.jsonl``: the index's ``station_event``
    (``SchedState.station_event``)."""

    def __call__(
        self,
        sid: str,
        kind: str,
        job_id: str | None,
        detail: str,
        *,
        cause: str | None = None,
        agent: str | None = None,
    ) -> None: ...


@dataclass
class StationInfo:
    state: StationState = "ready"
    health: float = 0.0
    jobs_seen: int = 0
    last_used: float = 0.0
    last_canary: float = 0.0
    canary_failures: int = 0
    last_canary_ok: float = 0.0
    owner: str | None = None
    lock: StationLock | None = None
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
    # the drain requests in force, as "drained by <who>: <why>": it stays out until all have ended
    drains: list[str] = field(default_factory=list)

    @property
    def drain_pending(self) -> str | None:
        """Who asked for a drain that waits for the current job or lease to end, and why."""
        return "; ".join(self.drains) if self.drains and self.state != "drained" else None


class StationBook:
    def __init__(
        self,
        inventory: Inventory | None,
        locks_dir: Path,
        results: ResultsTree | None = None,
        *,
        ewma_alpha: float = 0.3,
        quarantine_threshold: float = 0.5,
        quarantine_min_jobs: int = 4,
        persist: Callable[[str, StationInfo], None] | None = None,
        record_event: EventSink | None = None,
        initial: dict[str, dict[str, Any]] | None = None,
    ):
        self.inventory = inventory
        self.locks_dir = locks_dir
        self.results = results
        self.alpha = ewma_alpha
        self.q_threshold = quarantine_threshold
        self.q_min_jobs = quarantine_min_jobs
        self._persist = persist
        self._record_event = record_event
        self.on_state_change: Callable[[str, str, str, str], None] | None = None
        # False while a remote station's agent is lost (D19): it can't become ready then.
        self.reachable: Callable[[str], bool] = lambda sid: True
        # the agent that serves a station (None: served here), named in the events it causes
        self.agent_of: Callable[[str], str | None] = lambda sid: None
        # False while another host's process holds a remote station (its agent says so).
        self.free_elsewhere: Callable[[str], bool] = lambda sid: True
        # why a station is held by shared equipment out of service (decision 0039), or None:
        # nothing takes it then, jobs or canaries, so nothing switches that equipment
        self.held: Callable[[str], str | None] = lambda sid: None
        self.equipment: Any = None  # the daemon's EquipmentBook (sched/equipment.py)
        self._lock = threading.RLock()
        self._waiters: dict[str, dict[str, tuple[int, float]]] = {}
        # each waiter's project (decision 0017, section 1.4): stream F's arbitration key uses it
        self._waiter_projects: dict[str, str | None] = {}
        # fair share's usage ledger (the fairshare plug-in's, set at daemon start); None: today's
        # order (priority, then oldest first) and nothing charged
        self.fair: Ledger | None = None
        self._charged: dict[str, str | None] = {}  # owner -> the project its stations charge
        self._why: dict[str, tuple[str, bool]] = {}  # waiter -> why it's held back, told yet
        self.info: dict[str, StationInfo] = {}
        for st in inventory.stations if inventory else []:
            init = (initial or {}).get(st.qualified_id, {})
            self.info[st.qualified_id] = StationInfo(
                state=init.get("state", "ready"),
                health=float(init.get("health", 0.0)),
                jobs_seen=int(init.get("jobs_seen", 0)),
                last_used=float(init.get("last_used", 0.0)),
                last_canary=float(init.get("last_canary", 0.0)),
                canary_failures=int(init.get("canary_failures", 0)),
                drains=json.loads(init.get("drains") or "[]"),
            )

    def add(self, sid: str) -> None:
        """A station that joined after start (an agent registered)."""
        with self._lock:
            self.info.setdefault(sid, StationInfo())

    def note(
        self,
        sid: str,
        event: str,
        detail: str = "",
        job_id: str | None = None,
        *,
        agent: str | None = None,
    ) -> None:
        """An event that changes no state (``hold``, ``hold_end``, ``known_good``, decision
        0017, section 4.7; ``agent_back``, naming its ``agent``), in the station's
        ``history.jsonl`` and the index like the others, so a rebuild keeps it."""
        with self._lock:
            state = self.info[sid].state
            entry = {
                "at": iso(),
                "kind": event,
                "from": state,
                "to": state,
                "job_id": job_id,
                "detail": detail,
                **({"agent": agent} if agent else {}),
            }
            if self.results is not None:
                self.results.append_station_event(sid, entry)
            if self._record_event is not None:
                self._record_event(sid, event, job_id, detail, agent=agent)

    # queries ------------------------------------------------------------------------------------
    def state(self, sid: str) -> StationState:
        return self.info[sid].state

    def health(self, sid: str) -> float:
        return self.info[sid].health

    def last_used(self, sid: str) -> float:
        return self.info[sid].last_used

    def available(self, sid: str) -> bool:
        with self._lock:
            i = self.info.get(sid)
            return (
                i is not None
                and i.state in SCHEDULABLE
                and i.owner is None
                and self.held(sid) is None
            )

    # priority arbitration -----------------------------------------------------------------------
    def want(
        self,
        owner: str,
        sids: list[str],
        priority: int,
        since: float,
        project: str | None = None,
        *,
        only: bool = False,
    ) -> None:
        """Register a waiting job so higher-priority (then, with fair share, less-used projects',
        then older) jobs get a free station first. ``project``: the job's run's policy project
        (``projects.project_of``), which its stations' time is charged to. ``only``: it waits
        on these stations and no others (it no longer waits where an earlier call said)."""
        with self._lock:
            self._waiter_projects[owner] = project
            if only:
                for sid, w in self._waiters.items():
                    if sid not in sids:
                        w.pop(owner, None)
            for sid in sids:
                self._waiters.setdefault(sid, {})[owner] = (priority, -since)

    def unwant(self, owner: str) -> None:
        with self._lock:
            self._waiter_projects.pop(owner, None)
            self._why.pop(owner, None)
            for w in self._waiters.values():
                w.pop(owner, None)

    def lab_of(self, sid: str) -> str:
        """A station's lab: the inventory's, else its qualified id's prefix."""
        if self.inventory is not None:
            try:
                return self.inventory.get(sid).lab
            except KeyError:
                pass
        return sid.split("/", 1)[0] if "/" in sid else ""

    def _fair(self) -> Ledger | None:
        return self.fair if self.fair is not None and self.fair.enabled else None

    def _key(
        self,
        sid: str,
        priority: int,
        neg_since: float,
        project: str | None,
        seen: dict[str | None, tuple[bool, float]],
    ) -> tuple[Any, ...]:
        """Decision 0017, section 1.4: ``(priority, own(L, P), -share(L, P), -since)``; without
        fair share, today's ``(priority, -since)``. ``seen``: each project's part, computed
        once per decision (usage grows while stations are held: one project's waiters must
        compare by age alone)."""
        fair = self._fair()
        if fair is None:
            return (priority, neg_since)
        if project not in seen:
            lab = self.lab_of(sid)
            seen[project] = (fair.own(lab, project), -fair.share(lab, project))
        return (priority, *seen[project], neg_since)

    def _outranked(self, sid: str, owner: str) -> bool:
        waiters = self._waiters.get(sid, {})
        mine = waiters.get(owner)
        if mine is None:
            return False
        if self._fair() is None:
            return any(k > mine for o, k in waiters.items() if o != owner)
        seen: dict[str | None, tuple[bool, float]] = {}
        keys = {
            o: self._key(sid, *k, self._waiter_projects.get(o), seen) for o, k in waiters.items()
        }
        mk = keys[owner]
        top = max(((k, o) for o, k in keys.items() if o != owner), default=None)
        if top is None or top[0] <= mk:
            return False
        k, o = top
        theirs, project = self._waiter_projects.get(o), self._waiter_projects.get(owner)
        if k[0] == mk[0] and theirs != project and (k[1] != mk[1] or k[2] != mk[2]):
            # within the class, the project (not the age) decided: say so
            why = f"{sid} goes to project {theirs} first " + (
                f"(lab {self.lab_of(sid)}'s own project)" if k[1] != mk[1] else FAIR
            )
            self.info[sid].detail = why
            if self._why.get(owner, ("", False))[0] != why:
                self._why[owner] = (why, False)
        return True

    def held_back(self, owner: str) -> str | None:
        """Why fair share held this waiter back, once per reason (for its run's ``waiting``
        event)."""
        with self._lock:
            why, told = self._why.get(owner, ("", True))
            if told:
                return None
            self._why[owner] = (why, True)
            return why

    def contested(self, sid: str, priority: int, project: str | None, since: float) -> bool:
        """Would another project's waiter outrank a job of ``project`` on ``sid``? Then a
        held station isn't handed to it (lease reuse yields, decision 0017, section 1.6).
        Without fair share, never: lease reuse skips arbitration, as before."""
        with self._lock:
            if self._fair() is None:
                return False
            seen: dict[str | None, tuple[bool, float]] = {}
            mine = self._key(sid, priority, -since, project, seen)
            return any(
                self._waiter_projects.get(o) != project
                and self._key(sid, *k, self._waiter_projects.get(o), seen) > mine
                for o, k in self._waiters.get(sid, {}).items()
            )

    # ownership ----------------------------------------------------------------------------------
    def acquire(
        self,
        sid: str,
        owner: str,
        *,
        allow_states: set[str] | None = None,
        lease: bool = True,
        held_ok: bool = False,
    ) -> bool:
        """Take a station for ``owner``: state, priority and the per-station OS lock.

        ``lease=False`` is for maintenance (canaries, requalification): the station is held but
        not moved to ``leased``, since no job will end the lease.
        """
        return self.acquire_all(
            [sid], owner, allow_states=allow_states, lease=lease, held_ok=held_ok
        )

    def acquire_all(
        self,
        sids: list[str],
        owner: str,
        *,
        allow_states: set[str] | None = None,
        lease: bool = True,
        held_ok: bool = False,  # requalifying the equipment that holds it (decision 0039)
    ) -> bool:
        """Take every station in ``sids`` for ``owner``, or none (a multi-station job): each
        must be free and ``owner`` outranked on none of them, decided before any is taken, so
        a waiter on a later station isn't passed over because the owner stopped waiting once
        it had the first."""
        with self._lock:
            for sid in sids:
                i = self.info[sid]
                if i.owner is not None or i.state not in (allow_states or SCHEDULABLE):
                    return False
            for sid in sids if not held_ok else []:
                why = self.held(sid)
                if why is not None:
                    self.info[sid].detail = why
                    return False
            outranked = [sid for sid in sids if self._outranked(sid, owner)]  # every reason
            if outranked:
                return False
            for sid in sids:
                if not self.free_elsewhere(sid):
                    self.info[sid].detail = (
                        "in use on its agent's host"
                        if self.reachable(sid)
                        else "waiting for its agent to reconnect"
                    )
                    return False
            locks: list[StationLock] = []
            for sid in sids:
                lock = StationLock(self.locks_dir, sid)
                try:
                    lock.acquire()
                except StationBusy as e:
                    self.info[sid].detail = str(e)
                    for got in locks:
                        got.release()
                    return False
                locks.append(lock)
            # a job's station time is its project's; maintenance and interactive owners are
            # nobody's
            if owner in self._waiter_projects:
                self._charged[owner] = self._waiter_projects[owner]
            for sid, lock in zip(sids, locks, strict=True):
                i = self.info[sid]
                i.owner, i.lock = owner, lock
                if i.detail.endswith(FAIR) or i.detail.endswith("own project)"):
                    i.detail = ""
                if self.fair is not None and owner in self._charged:
                    self.fair.start(sid, self.lab_of(sid), self._charged[owner])
            self.unwant(owner)
            for sid in sids:
                if lease and self.info[sid].state == "ready":
                    self._set(sid, "lease", owner, f"leased to {owner}")
            return True

    def abandon(self, sid: str, owner: str, detail: str) -> None:
        """A job that died holding the station (an engine error): no teardown ran, so the board
        is in an unknown state. Suspect (its canary decides), and released."""
        with self._lock:
            i = self.info[sid]
            if i.owner != owner:
                return
            if i.state in ("leased", "resetting"):
                self._set(sid, "reset_failed", owner, detail)
        self.release(sid)

    def give_up(self, sid: str, detail: str) -> None:
        """Release a station that a job leased and didn't use. If its canary blamed the board, it
        keeps that state; if it blamed the hub or the link, or never ran, nothing is wrong with
        the station."""
        with self._lock:
            self._set(sid, "unused", self.info[sid].owner, detail)
        self.release(sid)

    def settle(self) -> list[str]:
        """At start nobody owns a station yet: one saved as in use was so when the last daemon
        stopped, and nothing else would end that. Suspect: its canary decides."""
        with self._lock:
            left = [sid for sid, i in self.info.items() if i.state in ("leased", "resetting")]
            for sid in left:
                self._set(sid, "reset_failed", None, "in use when the coordinator stopped")
                self._save(sid)
            for sid, i in self.info.items():
                # the job or lease a drain waited for went with the last daemon
                if i.drain_pending is not None:
                    self._set(sid, "drain", None, i.drain_pending)
                    self._save(sid)
        return left

    def hold(self, sid: str, owner: str) -> None:
        """Keep a station a job just used, for the next job of its run (lease reuse, D33): it
        stays owned (``owner`` names the hold), so no one else gets it."""
        with self._lock:
            i = self.info[sid]
            old, i.owner = i.owner, owner
            self._uncharge(old)
            i.detail = "held for the run's next job (lease reuse)"
            self._save(sid)

    def hand_over(self, sid: str, owner: str) -> None:
        """A held station to the job that reuses its lease."""
        with self._lock:
            i = self.info[sid]
            old, i.owner = i.owner, owner
            self._uncharge(old)
            i.detail = ""
            self.unwant(owner)
            if i.state == "ready":
                self._set(sid, "lease", owner, f"leased to {owner} (lease reused)")

    def pause_charge(self, sid: str) -> None:
        """Stop charging a station's time to its owner's project while maintenance runs on it
        (a pre-lease canary: charged to nobody, decision 0017, section 1.2)."""
        with self._lock:
            if self.fair is not None:
                self.fair.stop(sid)

    def resume_charge(self, sid: str) -> None:
        """Charge it again to the project of the job that still owns it."""
        with self._lock:
            owner = self.info[sid].owner
            if self.fair is not None and owner in self._charged:
                self.fair.start(sid, self.lab_of(sid), self._charged[owner])

    def release(self, sid: str) -> None:
        with self._lock:
            i = self.info[sid]
            if i.lock is not None:
                i.lock.release()
            owner = i.owner
            i.owner, i.lock = None, None
            i.last_used = time.time()
            if self.fair is not None:
                self.fair.stop(sid)
            self._uncharge(owner)
            if i.drain_pending is not None and i.state in ("ready", "suspect", "quarantined"):
                self._set(sid, "drain", None, i.drain_pending)
            self._save(sid)

    def _uncharge(self, owner: str | None) -> None:
        """Forget an owner's project once it owns nothing (the open charges stay, by station)."""
        if owner in self._charged and not any(x.owner == owner for x in self.info.values()):
            del self._charged[owner]

    # outcomes -----------------------------------------------------------------------------------
    def report_job(self, sid: str, record: TestRecord, teardown_ok: bool) -> StationState:
        """Update health and state after a job's station teardown."""
        with self._lock:
            i = self.info[sid]
            # Board and bench faults count against the station; a link fault is the agent's
            # (decision 0024, section 4), and an equipment fault the equipment's (0039): the
            # board stays as healthy as it was.
            station_diag = any(d.kind == "station" for d in record.diagnoses)
            own = any(
                d.kind == "station" and d.scope not in ("link", "equipment", "image")
                for d in record.diagnoses
            )
            i.jobs_seen += 1
            if own or not station_diag:
                i.health = self.alpha * (1.0 if own else 0.0) + (1 - self.alpha) * i.health
            if i.state == "leased":
                self._set(sid, "end_lease", record.job_id, "teardown running")
            if not teardown_ok:
                self._set(sid, "reset_failed", record.job_id, "station teardown failed")
            elif station_diag:
                codes = ",".join(sorted({d.code for d in record.diagnoses if d.kind == "station"}))
                if own and i.jobs_seen >= self.q_min_jobs and i.health > self.q_threshold:
                    self._set(
                        sid,
                        "health_threshold",
                        record.job_id,
                        f"station-diagnosis rate {i.health:.2f}: {codes}",
                    )
                else:
                    # only the link's codes: the agent's doing, not the station's
                    link = sorted({d.code for d in record.diagnoses if d.kind == "station"})
                    cause = link[0] if set(link) <= LINK_CODES else None
                    self._set(sid, "station_diagnosis", record.job_id, codes, cause=cause)
            elif i.state == "resetting":
                self._set(sid, "reset_ok", record.job_id, "")
            self._save(sid)
            return i.state

    def forgive(self, sid: str, health: float, jobs_seen: int, detail: str) -> None:
        """A fault later charged to shared equipment (decision 0039): the station's health goes
        back to what it was before, if no job has run on it since."""
        with self._lock:
            i = self.info[sid]
            if i.jobs_seen != jobs_seen or i.health <= health:
                return
            i.health = health
            self.note(sid, "forgiven", detail)
            self._save(sid)

    def forgive_canary(self, sid: str, detail: str) -> None:
        """A canary failure later charged to shared equipment: it doesn't count towards the
        two that quarantine the station."""
        with self._lock:
            i = self.info.get(sid)
            if i is None or i.canary_failures <= 0:
                return
            i.canary_failures -= 1
            self.note(sid, "forgiven", detail)
            self._save(sid)

    def report_device_gone(self, sid: str, detail: str) -> StationState:
        """A canary that couldn't find the board (unplugged, its port gone): suspect until a
        canary finds it again, and not counted as a canary failure."""
        with self._lock:
            self._set(sid, "device_gone", None, detail)
            self._save(sid)
            return self.info[sid].state

    def report_canary(self, sid: str, ok: bool, detail: str) -> StationState:
        with self._lock:
            i = self.info[sid]
            i.last_canary = time.time()
            if ok:
                i.canary_failures = 0
                i.last_canary_ok = time.time()
                if i.state != "ready":
                    self._set(sid, "canary_pass", None, detail)
            else:
                i.canary_failures += 1
                if i.canary_failures >= 2:
                    self._set(sid, "canary_fail_twice", None, detail)
                else:
                    self._set(sid, "canary_fail", None, detail)
            self._save(sid)
            return i.state

    def drain(self, sid: str, detail: str) -> StationState:
        """Take a station out of scheduling. A busy one finishes its job (or lease), then drains.
        A request for one that's already drained is kept too, beside the first."""
        detail = detail or "drain requested"
        with self._lock:
            i = self.info[sid]
            new = detail not in i.drains
            if new:
                i.drains.append(detail)
            if i.state not in ("leased", "resetting", "drained") and i.owner is None:
                self._set(sid, "drain", None, detail)
            elif new:
                self.note(sid, "drain_requested", detail)
            self._save(sid)
            return i.state

    def undrain(self, sid: str, detail: str) -> StationState:
        """Return a drained station, or one whose drain is pending, whoever asked for it."""
        with self._lock:
            i = self.info[sid]
            i.drains = []
            if i.state == "drained":
                self._set(sid, "undrain", None, detail)
            else:
                self.note(sid, "undrain", detail)
            self._save(sid)
            return i.state

    def end_drains(self, sid: str, ended: list[str]) -> None:
        """End these drain requests. The caller returns the station, if none is left."""
        with self._lock:
            i = self.info[sid]
            for d in [d for d in i.drains if d in ended]:
                i.drains.remove(d)
                self.note(sid, "drain_withdrawn", d)
            self._save(sid)

    def set_state(
        self,
        sid: str,
        event: str,
        detail: str = "",
        *,
        cause: str | None = None,
        agent: str | None = None,
    ) -> StationState:
        """``cause``: a link code (``LINK_CODES``) when the station's ``agent`` is the reason."""
        with self._lock:
            self._set(sid, event, None, detail, cause=cause, agent=agent)
            self._save(sid)
            return self.info[sid].state

    # internals ----------------------------------------------------------------------------------
    def _set(
        self,
        sid: str,
        event: str,
        job_id: str | None,
        detail: str,
        *,
        cause: str | None = None,
        agent: str | None = None,
    ) -> None:
        """Move a station on ``event``. ``cause``: a link code (``LINK_CODES``) when its agent,
        not the station, is why; it's recorded with the event (and the agent's name), so the
        report can tell an agent's outage from the station's own trouble. A station that goes
        suspect while its agent is unreachable gets ``agent_unreachable``."""
        i = self.info[sid]
        new = transition(i.state, event)
        if new == "ready" and i.state != "ready" and not self.reachable(sid):
            # e.g. a lease ending while the agent is unreachable: suspect, and the health
            # loop's canary returns it once the agent is back
            new = "suspect"
            detail = (detail + "; " if detail else "") + "its agent is unreachable"
        if cause is None and new == "suspect" and new != i.state and not self.reachable(sid):
            cause = "agent_unreachable"
        agent = (agent or self.agent_of(sid)) if cause is not None else None
        if new != i.state or event in ("lease", "canary_fail", "canary_pass", "requalify_fail"):
            entry = {
                "at": iso(),
                "kind": event,
                "from": i.state,
                "to": new,
                "job_id": job_id,
                "detail": detail,
                **({"cause": cause} if cause else {}),
                **({"agent": agent} if agent else {}),
            }
            old = i.state
            i.state = new
            if event == "requalify_pass":
                # every cycle passed: a fresh verdict on the board. Its old fault rate would
                # quarantine it again on its next fault (found on the bench, M6: a requalified
                # nRF52840 went back to quarantine on the next pulled cable)
                i.health = 0.0
            if self.on_state_change is not None and old != new:
                self.on_state_change(sid, old, new, detail)
            if new == "quarantined" and old != new:
                from hillab import audit

                audit.emit(
                    "station.quarantined",
                    actor=audit.SYSTEM,
                    subject=audit.Subject("station", sid),
                    lab=sid.split("/", 1)[0] if "/" in sid else None,
                    event=event,
                    job=job_id,
                    detail=detail,
                    previous=old,
                )
            if self.results is not None:
                self.results.append_station_event(sid, entry)
            if self._record_event is not None:
                self._record_event(
                    sid,
                    event if new == entry["from"] else f"{event}->{new}",
                    job_id,
                    detail,
                    cause=cause,
                    agent=agent,
                )
        if i.state == "ready" and i.drain_pending is not None:
            # drained while busy: now that it's free, take it out
            self._set(sid, "drain", job_id, i.drain_pending)

    def _save(self, sid: str) -> None:
        if self._persist is not None:
            self._persist(sid, self.info[sid])
