"""Fair share between projects (decision 0017, section 1): usage per (lab, project), decaying,
for station arbitration and run admission.

Station time is charged from ``StationBook.acquire`` to ``release`` to the project of the job
that took the station (a hold for lease reuse included); canaries, requalification and people's
interactive leases are charged to nobody. Usage decays with half-life
``scheduling.half_life``. A project's share on a lab is its usage there over its weight
(``repos[].share``). Within a priority class, the less-used project goes first: on a free
station (``StationBook``) and for a free run slot (``SchedState.claim_next``). With
``scheduling.fair_share: false`` the ledger is still kept (``/status`` shows it), but the order
is today's: priority, then oldest first.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from jigworks.home import Config, repo_project
from jigworks.sched.projects import LOCAL, project_of, row_project
from jigworks.util.timefmt import iso, parse_duration

SEED_HALF_LIVES = 8  # how far back the seed looks; older usage is under 1/256 of what it was


def station_lab(sid: str) -> str:
    """A station's lab from its qualified id (``lab/station``); "" for an unqualified one."""
    return sid.split("/", 1)[0] if "/" in sid else ""


class FairShare:
    """The usage ledger: decayed seconds per (lab, project), plus what's open now."""

    def __init__(
        self,
        config: Config,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ):
        self.config = config
        self.enabled = config.scheduling.fair_share
        self.half_life = parse_duration(config.scheduling.half_life)
        self.clock = clock
        self.wall = wall
        self._lock = threading.Lock()
        self._used: dict[tuple[str, str], tuple[float, float]] = {}  # (lab, P) -> (s, at)
        self._open: dict[str, tuple[str, str, float]] = {}  # sid -> (lab, P, since)
        self._weights = {repo_project(r): r.share for r in config.repos}
        self._own = {lab.id: set(lab.own_projects) for lab in config.labs}
        # run id -> project, for the runs admission ranked (so the ones it claimed): their
        # project while they run
        self.runs: dict[str, str] = {}

    # ------------------------------------------------------------------ the ledger
    def start(self, sid: str, lab: str, project: str | None) -> None:
        """A station taken by a job of ``project`` (at ``acquire``)."""
        with self._lock:
            self._open[sid] = (lab, project or LOCAL, self.clock())

    def stop(self, sid: str) -> None:
        """A station released: what it was owned for is charged to its project."""
        with self._lock:
            got = self._open.pop(sid, None)
            if got is None:
                return
            lab, project, since = got
            now = self.clock()
            self._add(lab, project, max(0.0, now - since), now)

    def seed(self, rows: Iterable[dict[str, Any]]) -> None:
        """Usage from the index's recent attempts (``Index.station_usage``, each row with a
        ``project``): an attempt's seconds, decayed from when it ended. Approximate: holds and
        a multi-station job's other stations aren't in the index."""
        with self._lock:
            now, wall = self.clock(), self.wall()
            for r in rows:
                sid, started, ms = r.get("station_id"), r.get("started_at"), r.get("duration_ms")
                if not sid or not started or not ms:
                    continue
                try:
                    t0 = datetime.fromisoformat(str(started).replace("Z", "+00:00")).timestamp()
                except ValueError:
                    continue
                seconds = ms / 1000.0
                age = max(0.0, wall - (t0 + seconds))
                lab = r.get("lab") or station_lab(sid)
                self._add(lab, r.get("project") or LOCAL, self._decay(seconds, age), now)

    def _add(self, lab: str, project: str, seconds: float, now: float) -> None:
        v, at = self._used.get((lab, project), (0.0, now))
        self._used[(lab, project)] = (self._decay(v, now - at) + seconds, now)

    def _decay(self, value: float, age: float) -> float:
        return value * 2.0 ** (-age / self.half_life)

    def _usage(self, now: float) -> dict[tuple[str, str], float]:
        """Seconds per (lab, project) at ``now``: decayed, plus the open charges (caller holds
        the lock)."""
        out = {k: self._decay(v, now - at) for k, (v, at) in self._used.items()}
        for lab, project, since in self._open.values():
            out[(lab, project)] = out.get((lab, project), 0.0) + max(0.0, now - since)
        return out

    def usage(self, lab: str, project: str | None) -> float:
        """Decayed seconds of ``project`` on ``lab``, open charges included (not weighted)."""
        with self._lock:
            return self._usage(self.clock()).get((lab, project or LOCAL), 0.0)

    # ------------------------------------------------------------------ the policy
    def weight(self, project: str | None) -> float:
        return self._weights.get(project or LOCAL, 1.0)

    def share(self, lab: str, project: str | None) -> float:
        """Usage on ``lab`` over the project's weight: the smaller goes first."""
        return self.usage(lab, project) / self.weight(project)

    def total(self, project: str | None) -> float:
        """Usage on every lab over the project's weight (admission)."""
        p = project or LOCAL
        with self._lock:
            used = sum(v for (_, q), v in self._usage(self.clock()).items() if q == p)
        return used / self.weight(p)

    def own(self, lab: str, project: str | None) -> bool:
        """Is it one of the lab's ``own_projects`` (first on its stations, within a class)?"""
        return project is not None and project in self._own.get(lab, ())

    def snapshot(self, running: dict[str, int], queued: dict[str, int]) -> dict[str, Any]:
        """``/status``'s ``share``: per project its weight, usage (seconds, decayed, not
        weighted) in all and per lab, and its running and queued runs."""
        with self._lock:
            used = self._usage(self.clock())
        labs: dict[str, dict[str, float]] = {}
        for (lab, p), v in used.items():
            if v >= 0.05:
                labs.setdefault(p, {})[lab] = round(v, 1)
        names = sorted(
            set(labs) | {p for p, n in running.items() if n} | {p for p, n in queued.items() if n}
        )
        return {
            "half_life_s": self.half_life,
            "fair_share": self.enabled,
            "projects": {
                p: {
                    "weight": self.weight(p),
                    "usage_s": round(sum(labs.get(p, {}).values()), 1),
                    "labs": dict(sorted(labs.get(p, {}).items())),
                    "running": running.get(p, 0),
                    "queued": queued.get(p, 0),
                }
                for p in names
            },
        }


def _recorded_project(config: Config, repo: str | None) -> str:
    """A recorded run's project: a local directory's run records its path as ``repo``."""
    if repo and os.path.isabs(repo) and not any(r.url == repo for r in config.repos):
        return LOCAL
    return project_of(config, repo)


def attach(daemon: Any) -> None:
    """At daemon start, once the station book exists: the usage ledger, seeded from the index's
    attempts of the last 8 half-lives, as the book's ``fair``."""
    fair = FairShare(daemon.config)
    since = datetime.fromtimestamp(fair.wall(), UTC) - timedelta(
        seconds=SEED_HALF_LIVES * fair.half_life
    )
    rows = daemon.state.station_usage(iso(since))
    fair.seed(
        {
            **r,
            "lab": daemon.station_lab(r["station_id"]) or station_lab(r["station_id"]),
            "project": _recorded_project(daemon.config, r.get("repo")),
        }
        for r in rows
    )
    daemon.stations.fair = fair


def rank(daemon: Any) -> Any:
    """The admission rank for ``SchedState.claim_next(rank=...)``: a queued row's
    ``(running runs of its project / weight, its usage on every lab / weight)``; None keeps
    today's order (priority, then FIFO), as with ``fair_share: false``."""
    fair: FairShare | None = getattr(daemon.stations, "fair", None)
    if fair is None or not fair.enabled:
        return None
    running = set(daemon.running)
    # forget runs that ended; queued ones come back below when they're ranked
    fair.runs = {r: p for r, p in fair.runs.items() if r in running}
    counts: dict[str, int] = {}
    for p in fair.runs.values():
        counts[p] = counts.get(p, 0) + 1

    totals: dict[str, float] = {}  # once per claim: one project's rows compare by age alone

    def key(row: dict[str, Any]) -> tuple[float, float]:
        p = row_project(daemon.config, row)
        fair.runs[row["run_id"]] = p  # the claimed one stays: it's running now
        if p not in totals:
            totals[p] = fair.total(p)
        return (counts.get(p, 0) / fair.weight(p), totals[p])

    return key


def snapshot(daemon: Any) -> dict[str, Any]:
    """``/status``'s ``share``: each project's running and queued runs, usage and share."""
    count: dict[str, dict[str, int]] = {"running": {}, "queued": {}}
    for q in daemon.state.queue():
        by = count.get(q["state"])
        if by is not None:
            p = row_project(daemon.config, q)
            by[p] = by.get(p, 0) + 1
    fair = daemon.stations.fair or FairShare(daemon.config)
    return fair.snapshot(count["running"], count["queued"])


class FairSharePlugin:
    """Fair share as a plug-in (decision 0020): active with ``scheduling.fair_share`` (the
    default). Without it: priority, then oldest first, whatever the project."""

    name = "fairshare"

    def configured(self, config: Any) -> bool:
        return bool(config.scheduling.fair_share)

    def stations_ready(self, daemon: Any) -> None:
        attach(daemon)

    def queue_rank(self, daemon: Any) -> Any:
        return rank(daemon)

    def status(self, daemon: Any) -> dict[str, Any]:
        return {"share": snapshot(daemon)}


plugin = FairSharePlugin()
