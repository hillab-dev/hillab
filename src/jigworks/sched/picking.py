"""Which stations a job's next attempt gets: the lab's rules, confirmation of boot failures, multi-
node topologies.

Functions of the engine (``eng``), split from ``engine.py`` (decision 0020, section 6)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from jigworks.records.models import (
    DiagnosisRecord,
)
from jigworks.sched import holds
from jigworks.sched.matcher import (
    Candidate,
    assign_in_one_lab,
    assignable,
    choose,
    could_match,
    role_candidates,
)
from jigworks.sched.runstate import (
    HANG_CODES,
    PRIORITY_VALUE,
    JobState,
    PreparedRun,
)

if TYPE_CHECKING:
    from jigworks.sched.engine import Engine


def blocked(eng: Engine, p: PreparedRun, js: JobState) -> str | None:
    """None if runnable, 'wait' if inputs pending, else a skip reason."""
    for dep_key in js.job.depends_on:
        dep = p.jobs.get(dep_key)
        if dep is None:
            continue
        if not dep.done:
            return "wait"
        if dep.status != "passed":
            if dep_key in js.job.needs:
                return "needs_not_met"
            return "build_failed" if dep.job.kind == "build" else "dependency_failed"
    return None


# ------------------------------------------------------------------ labs (decision 0014)
def allowed(eng: Engine, p: PreparedRun, cands: list[Candidate]) -> list[Candidate]:
    """The candidates in labs that allow this run's project, served by a host that has their
    drivers."""
    project = eng.config.project_of(p.request.repo)
    lacking = missing_drivers(eng, cands)
    return [
        c
        for c in cands
        if eng.config.lab_allows(c.station.lab, project) and c.station.qualified_id not in lacking
    ]


def not_allowed(eng: Engine, p: PreparedRun, cands: list[Candidate]) -> str:
    project = eng.config.project_of(p.request.repo)
    lacking = missing_drivers(eng, cands)
    labs = sorted({c.station.lab for c in cands})
    if lacking:  # only the labs that refuse, when drivers are also why
        labs = [lab for lab in labs if not eng.config.lab_allows(lab, project)]
    refused = (
        f"stations in lab(s) {', '.join(labs)} match, but "
        f"{'they don' if len(labs) > 1 else 'it doesn'}'t allow project {project!r}"
    )
    if not lacking:
        return refused
    why = "; ".join(f"{sid}: {msg}" for sid, msg in sorted(lacking.items()))
    return f"{refused}; {why}" if labs else f"stations match, but {why}"


def missing_drivers(eng: Engine, cands: list[Candidate]) -> dict[str, str]:
    """Stations whose agent lacks one of their drivers, by its last profile (decision 0021):
    what it lacks. An agent that sent no drivers, or none yet, isn't held against them."""
    remote = [c for c in cands if c.station.agent is not None]
    if not remote:
        return {}
    from jigworks import placement
    from jigworks.remote.registry import read_profiles
    from jigworks.station.drivers import station_requirements

    profiles = read_profiles(eng.home.root / "agents")
    out: dict[str, str] = {}
    for c in remote:
        agent = c.station.agent
        assert agent is not None
        if agent.name not in profiles:
            continue
        place = placement.place_from_profile(f"agent {agent.name}", profiles[agent.name])
        needs = [r for r in station_requirements(c.station) if r.axis == "driver"]
        unmet = placement.fit(needs, place).unmet
        if unmet:
            names = ", ".join(r.value for r in unmet)
            out[c.station.qualified_id] = f"agent {agent.name} has no {names} driver installed"
    return out


def pick_station(eng: Engine, p: PreparedRun, js: JobState) -> Candidate | None:
    assert eng.inventory is not None
    cands = could_match(eng.inventory, js.job.requires, js.job.target)
    if p.request.station:
        cands = [c for c in cands if p.request.station in (c.station.id, c.station.qualified_id)]
    matched, cands = cands, allowed(eng, p, cands)
    if not cands:
        eng._finish(
            p,
            js,
            "broken",
            reason="unschedulable",
            diagnosis=DiagnosisRecord(
                code="unschedulable",
                kind="station",
                message=not_allowed(eng, p, matched)
                if matched
                else f"no station in inventory matches {js.job.requires} for target {js.job.target}",
            ),
        )
        return None
    held = holds.take(eng, p, js, cands)
    if held is not None:
        return held
    from jigworks.sched.projects import project_of

    alive = ("ready", "leased", "resetting", *eng.recoverable_states)
    # Prefer stations this job hasn't failed on; fall back to the same station once its
    # canary has passed if no other matching station can ever free up.
    others = [
        c
        for c in cands
        if c.station.qualified_id not in js.excluded_stations
        and eng.stations.state(c.station.qualified_id) in alive
    ]
    pool = others if others else cands
    # it waits only where it would take a station: a waiter on one it won't take would
    # hold others back there (and end another run's hold on it) for nothing
    eng.stations.want(
        js.job_id,
        [c.station.qualified_id for c in pool],
        PRIORITY_VALUE.get(p.request.priority, 50),
        js.queued_at,
        project_of(eng.config, p.request.repo),
        only=True,
    )
    for _ in range(len(pool)):
        c = choose(
            pool,
            is_available=eng.stations.available,
            health=eng.stations.health,
            last_used=eng.stations.last_used,
        )
        if c is None:
            break
        if eng.stations.acquire(c.station.qualified_id, js.job_id):
            js.waiting_since = None
            return c
        pool = [x for x in pool if x is not c]
    if why := eng.stations.held_back(js.job_id):
        eng.listener("waiting", {"job": js.job.key, "for": "a station", "why": why})
    if unrecoverable(eng, js, cands):
        eng._finish(p, js, "broken", reason="no_healthy_station")
        return None
    now = time.monotonic()
    if js.waiting_since is None:
        js.waiting_since = now
    elif js.attempts and now - js.waiting_since > js.job.timeout_s:
        eng._finish(p, js, "broken", reason="no healthy station before the job timeout")
    return None


def check_confirm(eng: Engine, p: PreparedRun, js: JobState) -> None:
    """Two boot failures, or consoles gone silent mid-test, where every station involved
    then passed its canary: it's the code, not the lab (decisions 0002 and 0004). Any
    involved station quarantined instead: the lab."""
    record = js.attempts[-1]
    involved = {sid for sid, _ in js.boot_failures}
    if any(eng.stations.state(sid) in ("quarantined", "drained") for sid in involved):
        js.confirming = False
        eng._finish(
            p,
            js,
            "broken",
            record=record,
            reason="boot failures on stations that then failed their canary",
        )
        return
    if all(eng.stations.info[sid].last_canary_ok > when for sid, when in js.boot_failures):
        js.confirming = False
        record.status = "failed"
        hang = any(d.code in HANG_CODES for a in js.attempts for d in a.diagnoses)
        what = "went silent mid-test" if hang else "failed to boot"
        record.diagnoses.append(
            DiagnosisRecord(
                code="hang_confirmed" if hang else "boot_failure_confirmed",
                kind="code",
                message=f"the image {what} {len(js.boot_failures)} times on stations whose canary then passed: {', '.join(sorted(involved))}",
            )
        )
        eng.results.write_record(record)
        eng._finish(p, js, "failed", record=record)
        return
    if js.waiting_since is not None and time.monotonic() - js.waiting_since > js.job.timeout_s:
        js.confirming = False
        eng._finish(
            p,
            js,
            "broken",
            record=record,
            reason="station canaries did not finish before the job timeout",
        )


def lab_roles(eng: Engine, p: PreparedRun, js: JobState) -> list[str] | None:
    """The roles of a multi-node topology this lab job needs a station each for."""
    if js.job.kind != "test" or js.job.provider != "lab":
        return None
    test = p.plan.test_by_id(js.job.test_id or "")
    if test is None:
        return None
    topo = p.plan.topology_for(test)[1]
    return topo.roles if len(topo.nodes) > 1 else None


def pick_stations(
    eng: Engine, p: PreparedRun, js: JobState, roles: list[str]
) -> dict[str, Candidate] | None:
    """One station per role, acquired together or not at all (M4)."""
    assert eng.inventory is not None
    matched = role_candidates(eng.inventory, js.job.requires, js.job.target, roles)
    by_role = {r: allowed(eng, p, cs) for r, cs in matched.items()}
    if not assignable(by_role):
        short = [r for r, c in by_role.items() if not c]
        if short and all(matched[r] for r in short):
            why = not_allowed(eng, p, [c for r in short for c in matched[r]])
        elif short:
            why = f"no station matches role(s) {', '.join(short)}"
        else:
            why = f"not enough distinct stations in one lab for roles {', '.join(roles)}"
        eng._finish(
            p,
            js,
            "broken",
            reason="unschedulable",
            diagnosis=DiagnosisRecord(
                code="unschedulable",
                kind="station",
                message=f"{why} (requires {js.job.requires}, target {js.job.target})",
            ),
        )
        return None
    every = sorted({c.station.qualified_id for cs in by_role.values() for c in cs})
    from jigworks.sched.projects import project_of

    project = project_of(eng.config, p.request.repo)
    eng.stations.want(
        js.job_id, every, PRIORITY_VALUE.get(p.request.priority, 50), js.queued_at, project
    )
    alive = ("ready", "leased", "resetting", *eng.recoverable_states)

    def rank(c: Candidate) -> tuple[bool, float, float, str]:
        sid = c.station.qualified_id
        fresh = sid not in js.excluded_stations and eng.stations.state(sid) in alive
        return (not fresh, eng.stations.health(sid), eng.stations.last_used(sid), sid)

    # Stations free now, best first; one each, by matching (a role's best may be the only
    # station another role can use).
    free = {
        r: sorted((c for c in cs if eng.stations.available(c.station.qualified_id)), key=rank)
        for r, cs in by_role.items()
    }
    plan = assign_in_one_lab(free)
    # All or nothing, arbitrated on every station before any is taken (a waiter on the
    # second station mustn't lose it to a job that stopped waiting once it had the first).
    if plan is None or not eng.stations.acquire_all(
        [plan[r].station.qualified_id for r in roles], js.job_id
    ):
        if why := eng.stations.held_back(js.job_id):
            eng.listener("waiting", {"job": js.job.key, "for": "stations", "why": why})
        if any(unrecoverable(eng, js, by_role[r]) for r in roles):
            eng._finish(p, js, "broken", reason="no_healthy_station")
            return None
        now = time.monotonic()
        if js.waiting_since is None:
            js.waiting_since = now
        elif js.attempts and now - js.waiting_since > js.job.timeout_s:
            eng._finish(p, js, "broken", reason="no healthy stations before the job timeout")
        return None
    js.waiting_since = None
    return {r: plan[r] for r in roles}


def unrecoverable(eng: Engine, js: JobState, cands: list[Candidate]) -> bool:
    """True when no matching station is ready, leased or resetting (so none will free up)."""
    waiting = ("ready", "leased", "resetting", *eng.recoverable_states)
    return not any(eng.stations.state(c.station.qualified_id) in waiting for c in cands)
