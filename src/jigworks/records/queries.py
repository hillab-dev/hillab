"""The index's history queries (``jigworks history``, the history API, reports): jobs, runs,
attempts and station events over time."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    and_,
    case,
    func,
    literal,
    or_,
    select,
)

from jigworks.records.schema import (
    attempt_t,
    job_t,
    repo_in,
    run_t,
    station_event_t,
)

if TYPE_CHECKING:
    from jigworks.records.index import Index

log = logging.getLogger("jigworks.index")


IN_CHUNK = 500  # ids per IN (...) list: a soak's run list can pass the parameter limits


def long_ids(ids: Iterable[str] | None) -> list[list[str]] | None:
    """``ids`` in chunks of 500 when there are more than that; else None (one query)."""
    if ids is None:
        return None
    unique = sorted(set(ids))
    if len(unique) <= IN_CHUNK:
        return None
    return [unique[i : i + IN_CHUNK] for i in range(0, len(unique), IN_CHUNK)]


def own_args(scope: dict[str, Any]) -> dict[str, Any]:
    """A query method's own arguments (its ``locals()`` at the start), to call it again."""
    return {k: v for k, v in scope.items() if k not in ("self", "ix", "ids")}


def history_where(
    ix: Index,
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
        conds.append(repo_in(run_t.c.repo, repos))
    if visible_repos is not None and visible_stations is not None:
        conds.append(
            or_(
                repo_in(run_t.c.repo, visible_repos),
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
    ix: Index,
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
    ids = long_ids(run_ids)
    if ids is not None:
        kw = own_args(locals())
        got: list[dict[str, Any]] = []
        for chunk in ids:
            got += history_jobs(ix, **{**kw, "run_ids": chunk})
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
    conds = history_where(
        ix,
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
        run_t.c.dirty,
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
    with ix.engine.connect() as c:
        return [dict(r._mapping) for r in c.execute(q)]


def history_runs(
    ix: Index,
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
    ids = long_ids(run_ids)
    if ids is not None:
        kw = own_args(locals())
        found: dict[str, dict[str, Any]] = {}
        for chunk in ids:
            for r in history_runs(ix, **{**kw, "run_ids": chunk}):
                found[r["id"]] = r
        return [found[k] for k in sorted(found, reverse=True)]
    conds = history_where(
        ix,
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
    with ix.engine.connect() as c:
        return [dict(r._mapping) for r in c.execute(q)]


def attempts_between(
    ix: Index,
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

    View: ``lanes`` (None: all) are the stations the caller sees; an attempt on another
    station isn't returned, nor one on no station (a build, host or emulated job) unless
    its job is visible. ``visible``: its run's repo is in ``visible_repos`` or its job's
    (final) station in ``visible_stations`` (both None: every attempt is visible). Filters: ``repos`` (a
    project's), ``lab``, ``station``, ``run_ids``; ``repos`` and ``run_ids`` return only
    visible attempts (a redacted bar never answers "which runs are these"). ``run_ids``
    past 500: queried 500 at a time and merged."""
    ids = long_ids(run_ids)
    if ids is not None:
        kw = own_args(locals())
        got: list[dict[str, Any]] = []
        for chunk in ids:
            got += attempts_between(ix, **{**kw, "run_ids": chunk})
        got.sort(key=lambda a: (a["job_id"], a["n"]))
        got.sort(key=lambda a: a["started_at"], reverse=True)
        return got[:limit] if limit is not None else got
    visible_named = visible_repos is not None and visible_stations is not None
    # through a lab, by the job's (final) station, as the run routes and history judge it:
    # a job is whole on every lane or redacted on every lane
    seen: Any = (
        or_(
            repo_in(run_t.c.repo, visible_repos or ()),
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
        named.append(repo_in(run_t.c.repo, repos))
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
    with ix.engine.connect() as c:
        rows = [dict(r._mapping) for r in c.execute(q)]
    for r in rows:
        r["visible"] = bool(r["visible"])
    return rows


def station_events_between(
    ix: Index,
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
        select(func.max(ev.c.id)).where(*before, ev.c.kind.like("%->%")).group_by(ev.c.station_id)
    )
    last_hold = (
        select(func.max(ev.c.id))
        .where(*before, ev.c.kind.in_(["hold", "hold_end", "restore", "known_good"]))
        .group_by(ev.c.station_id)
    )
    with ix.engine.connect() as c:
        prior_ids = set(c.execute(last_change).scalars()) | set(c.execute(last_hold).scalars())
        rows = [
            dict(r._mapping)
            for r in c.execute(select(ev).where(*conds, ev.c.at >= since_iso, ev.c.at < until_iso))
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
