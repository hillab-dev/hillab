"""Lease reuse (D33): a Linux station kept after a pass, with its image on the board, for the run's
next job.

Functions of the engine (``eng``), split from ``engine.py`` (decision 0020, section 6)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from jigworks.records.models import (
    TestRecord,
)
from jigworks.sched import job_attempts, picking
from jigworks.sched.matcher import (
    Candidate,
    could_match,
)
from jigworks.sched.runstate import (
    PRIORITY_VALUE,
    JobState,
    PreparedRun,
)
from jigworks.station.inventory import Station

if TYPE_CHECKING:
    from jigworks.sched.engine import Engine


@dataclass
class ImageHold:
    """A Linux station kept after a job that passed, with its image on the board: a scheduling
    state on the run's lease (D33), not a lease of its own."""

    image: tuple[str, ...]  # the build jobs whose artifact is on the board
    last: JobState  # the job that wrote it or last booted it (the known-good write's)
    since: float = field(default_factory=time.monotonic)


# a hold no job takes within this ends (its follower isn't runnable: backoff, other station)
HOLD_WAIT_S = 60.0


def writes_images(station: Station) -> bool:
    """A Linux station: its flash driver writes a whole image (minutes, not an MCU's seconds),
    so lease reuse is worth it (D33)."""
    from jigworks.station.linux import BOOTLOADER_FLASH

    return any(d.flash is not None and d.flash.driver in BOOTLOADER_FLASH for d in station.devices)


def shares(eng: Engine, p: PreparedRun, js: JobState) -> bool:
    """A job that may share its lease: a trusted run's single-station lab test that asks."""
    if p.request.trust != "trusted" or js.job.kind != "test" or js.job.provider != "lab":
        return False
    test = p.plan.test_by_id(js.job.test_id or "")
    return bool(test is not None and test.share_lease and not picking.lab_roles(eng, p, js))


def image_of(p: PreparedRun, js: JobState) -> tuple[str, ...]:
    return tuple(sorted(k for k in js.job.depends_on if p.jobs[k].job.kind == "build"))


def find_follower(eng: Engine, p: PreparedRun, sid: str, image: tuple[str, ...]) -> JobState | None:
    """A queued job of the run that could take a held station now."""
    assert eng.inventory is not None
    now = time.monotonic()
    for js in p.jobs.values():
        if js.status != "queued" or js.confirming or now < js.not_before:
            continue
        if sid in js.excluded_stations or not shares(eng, p, js):
            continue
        if image_of(p, js) != image or picking.blocked(eng, p, js) is not None:
            continue
        cands = picking.allowed(eng, p, could_match(eng.inventory, js.job.requires, js.job.target))
        if p.request.station:
            cands = [c for c in cands if p.request.station in (c.station.id, sid)]
        if any(c.station.qualified_id == sid for c in cands):
            return js
    return None


def hold(eng: Engine, p: PreparedRun, js: JobState, station: Station, record: TestRecord) -> bool:
    """After a job: keep its station for a follower, if one can use it (and it may)."""
    if record.status != "passed" or eng._cancel.is_set() or not shares(eng, p, js):
        return False
    if not writes_images(station):
        return False  # MCU stations never share: their flash takes seconds
    sid, image = station.qualified_id, image_of(p, js)
    with eng._cv:
        follower = find_follower(eng, p, sid, image)
        if follower is None:
            return False
        p.holds[sid] = ImageHold(image, js)
        eng.stations.hold(sid, f"hold:{p.run.run_id}")
        eng.stations.note(
            sid,
            "hold",
            f"held for run {p.run.run_id}'s next job after {js.job.key}",
            job_id=js.job_id,
        )
    eng.listener("lease_held", {"station": sid, "job": js.job.key, "next": follower.job.key})
    return True


def take(eng: Engine, p: PreparedRun, js: JobState, cands: list[Candidate]) -> Candidate | None:
    """A station held for this run, if this job may follow on it (caller holds _cv)."""
    if not p.holds or not shares(eng, p, js):
        return None
    from jigworks.sched.projects import project_of

    image = image_of(p, js)
    priority = PRIORITY_VALUE.get(p.request.priority, 50)
    project = project_of(eng.config, p.request.repo)
    for c in cands:
        sid = c.station.qualified_id
        h = p.holds.get(sid)
        if h is None or h.image != image or sid in js.excluded_stations:
            continue
        if eng.stations.contested(sid, priority, project, js.queued_at):
            # another project's job goes first (fair share): the hold ends, and the
            # station is arbitrated once its known-good image is back
            end(eng, p, sid)
            continue
        del p.holds[sid]
        eng.stations.hand_over(sid, js.job_id)
        js.reuse_image = True
        js.waiting_since = None
        eng.listener("lease_reused", {"station": sid, "job": js.job.key})
        return c
    return None


def end_idle(eng: Engine, p: PreparedRun) -> None:
    """Holds no job can take any more, or not soon enough (caller holds _cv)."""
    for sid, h in list(p.holds.items()):
        stale = eng._cancel.is_set() or time.monotonic() - h.since > HOLD_WAIT_S
        if stale or find_follower(eng, p, sid, h.image) is None:
            end(eng, p, sid)


def end(eng: Engine, p: PreparedRun, sid: str) -> None:
    """The known-good image back, then the station released (on a thread: it's a write)."""
    assert eng.inventory is not None
    h = p.holds.pop(sid)
    station = eng.inventory.get(sid)

    eng.stations.note(sid, "hold_end", f"hold of run {p.run.run_id} ended", job_id=h.last.job_id)

    def end() -> None:
        try:
            try:
                written = job_attempts.reflash(eng, sid, station)
            except Exception as e:
                eng.stations.note(sid, "known_good", f"error: {e}")
                raise
            if written is not None:
                eng.stations.note(sid, "known_good", "ok" if written.ok else written.message)
                with eng._cv:
                    job_attempts.count(h.last, "known_good_writes", 1)
                    eng._save_run(p)
        finally:
            eng.stations.release(sid)
            with eng._cv:
                eng._cv.notify_all()

    eng.listener("lease_ended", {"station": sid})
    t = threading.Thread(target=end, daemon=True, name=f"hold-end:{sid}")
    p.hold_ends.append(t)
    t.start()
