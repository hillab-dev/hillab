"""Rebuilding the index from the results tree (records are the source of truth; decision 0017,
sections 2.7-2.8)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    create_engine,
    delete,
    insert,
    select,
)

from hillab.records import ingest
from hillab.records.index import SQLITE_SIDECARS, is_db_url, private_file
from hillab.records.schema import (
    meta_t,
    metadata,
    station_event_t,
    station_t,
)
from hillab.util.timefmt import iso

if TYPE_CHECKING:
    from hillab.records.index import Index

log = logging.getLogger("hillab.index")


# station states a rebuild keeps from a station's history: taken out of service by a person or
# by health; any other state was a moment's (a lease, a reset) and comes back ready
KEPT_STATES = frozenset({"quarantined", "drained"})


REBUILDING = "rebuilding"  # meta's row while a rebuild runs: an index with it is half built


def _drains_after(drains: list[str], e: dict[str, Any]) -> list[str]:
    """A station's drain requests in force after one more event of its history."""
    kind, detail = e.get("kind"), e.get("detail") or ""
    if kind in ("undrain", "requalify_pass"):
        return []
    if kind == "drain_withdrawn":
        return [d for d in drains if d != detail]
    if kind == "drain_requested" or (kind == "drain" and not drains):
        return [*drains, *([detail] if detail and detail not in drains else [])]
    return drains


def drop(path: Path | str) -> str | None:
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
        private_file(Path(path))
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
            return drop(path)
        with engine.begin() as c:
            metadata.drop_all(c, tables=[t for t in metadata.sorted_tables if t is not meta_t])
            c.execute(delete(meta_t).where(meta_t.c.key != REBUILDING))
        return previous
    finally:
        engine.dispose()


def rebuild(
    cls: type[Index],
    path: Path | str,
    results_root: Path,
    *,
    plugin_dirs: dict[str, Path] | None = None,
    store_id: str | None = None,
) -> Index:
    """Recreate the index from the results tree (records are the source of truth;
    decision 0017, sections 2.7-2.8). Its own tables are dropped and refilled, one
    transaction per run; each station's state comes from the last entry of its history
    (quarantined and drained stay so, others are ready; health starts over). A run.json or
    record that can't be read is skipped (``rebuild_skipped``). Sessions are kept unless
    the index belonged to another results tree. Plug-ins refill their own tables
    (``plugins.rebuild_index``); ``plugin_dirs`` may point one at its directory (the audit
    log's: ``{"audit": path}``; default: the home's ``audit/`` beside ``results/``). The index then belongs to ``store_id`` (default: ``results/.store-id``).
    ``meta.rebuilding`` is written before anything is dropped and removed last: an index
    with it was left half built, and writers refuse it (``store.claim_index``).

    The caller holds the writer lock; the queue, leases and poll state start empty, so runs
    left queued or running need ``store.settle_unfinished``."""
    from hillab.records.writer import ResultsTree

    if store_id is None:
        sid_file = results_root / ".store-id"
        store_id = sid_file.read_text(encoding="utf-8").strip() if sid_file.exists() else None
    previous = drop(path)
    idx = cls(path)
    if previous is not None and previous != store_id:
        from hillab import plugins

        plugins.index_foreign(idx)  # another results tree's: its logins (auth)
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
            ingest.upsert_run(c, run)
            for rec in records:
                ingest.ingest_record(c, rec, run.commit)
    stations_dir = results_root / "stations"
    for f in sorted(stations_dir.glob("*/history.jsonl")) if stations_dir.is_dir() else []:
        sid = f.parent.name.replace("__", "/")
        events: list[dict[str, Any]] = []
        last: str | None = None
        drains: list[str] = []  # the requests in force, as StationBook kept them
        for line in f.read_text(encoding="utf-8").splitlines():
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
                    "cause": e.get("cause"),
                    "agent": e.get("agent"),
                }
            )
            last = e.get("to") or last
            drains = _drains_after(drains, e)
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
                    drains=json.dumps(drains) if drains else None,
                    updated_at=iso(),
                )
            )
    from hillab import plugins

    plugins.rebuild_index(idx, results_root, dict(plugin_dirs or {}))
    if store_id:
        idx.set_store_id(store_id)
    with idx._lock, idx.engine.begin() as c:  # last: the index is whole
        c.execute(delete(meta_t).where(meta_t.c.key == REBUILDING))
    return idx
