"""The store (decision 0017, section 2): what a home must keep, the store's id, runs lost by a
restore or a rebuild, rebuilding the index, and the store's status. Core's: the S3 mirror and
``hillab store pull`` are the mirror plug-in's (``hillab.service.store``)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from hillab.home import Config, Home
    from hillab.records.index import Index

log = logging.getLogger("hillab.store")

DurableKind = Literal["records", "log", "state"]


@dataclass(frozen=True)
class Durable:
    """A path a backup must keep: records (``results/``), the log (``audit/``) or state (config,
    tokens, approvals...). ``sensitive``: holds credentials (``backup --no-secrets`` leaves out
    the values of ``secrets/``; the other sensitive paths, and ``config.yaml``, stay in)."""

    path: Path
    kind: DurableKind
    sensitive: bool


# names at the top of a home that are caches, the index, locks or a restore's own: never
# durable, so an inventory there isn't kept, and a restore never writes there
NOT_DURABLE = frozenset(
    {
        "index.db",
        "work",
        "envs",
        "envs-untrusted",
        "toolchains",
        "toolchains-untrusted",
        "artifacts",
        "report",
        "cache",
        "agent",
        "writer.lock",
        "tokens.lock",
        "daemon.sock",
        "MANIFEST.json",
    }
)


def not_durable_name(top: str) -> bool:
    """``top`` (a name at the top of a home) is never durable: see ``NOT_DURABLE``; also the
    index's sidecars and hidden names (temporary files, a restore's staging)."""
    return top in NOT_DURABLE or top.startswith(("index.db", "."))


def inventory_path(home: Home, config: Config) -> Path | None:
    """``config.yaml: inventory``: ``~`` expanded, a relative path taken relative to the home
    (not the current directory), resolved. The daemon loads it from there and a backup keeps
    it from there."""
    if not config.inventory:
        return None
    inv = Path(config.inventory).expanduser()
    if not inv.is_absolute():
        inv = home.root / inv
    return inv.resolve()


def _fixed(home: Home) -> list[Durable]:
    return [
        Durable(home.runs, "records", False),
        Durable(home.stations, "records", False),
        Durable(home.store_id_file, "records", False),
        Durable(home.audit, "log", False),
        Durable(home.config_path, "state", False),
        Durable(home.tokens, "state", True),
        Durable(home.agents, "state", True),
        Durable(home.approvals, "state", False),
        Durable(home.triage, "state", False),
        Durable(home.auth, "state", True),
        Durable(home.secrets, "state", True),
    ]


def _inventory(home: Home, config: Config, fixed: list[Durable]) -> tuple[Path | None, str | None]:
    """The inventory as a durable path (spelt from ``home.root`` when inside the home), or why
    it isn't one."""
    inv = inventory_path(home, config)
    if inv is None:
        return None, None
    root = home.root.resolve()
    if inv.is_relative_to(root):
        rel = inv.relative_to(root)
        if not rel.parts:
            return None, f"inventory: {config.inventory} is the home itself"
        if not_durable_name(rel.parts[0]):
            return None, f"inventory: {inv} is in the home's {rel.parts[0]}, which isn't kept"
        inv = home.root / rel
    if any(inv == d.path or inv.is_relative_to(d.path) for d in fixed):
        return None, None  # inside a path kept anyway
    if any(d.path.is_relative_to(inv) for d in fixed) or home.index_db.is_relative_to(inv):
        return None, f"inventory: {inv} holds the home's own files"
    return inv, None


def durable(home: Home, config: Config) -> list[Durable]:
    """Every path of ``home`` that must be kept (decision 0017, section 2.12); everything else
    is cache or derived. Paths may not exist yet. The inventory is in it unless it's inside
    another of them, or would take in the home itself, another of them, the index or a cache
    (``inventory_left_out`` says why)."""
    out = _fixed(home)
    inv, _ = _inventory(home, config, out)
    if inv is not None:
        out.append(Durable(inv, "state", False))
    return out


def inventory_left_out(home: Home, config: Config) -> str | None:
    """Why ``durable()`` leaves the configured inventory out (None: it doesn't)."""
    return _inventory(home, config, _fixed(home))[1]


def store_id(home: Home) -> str:
    """The results tree's id (``results/.store-id``, a ULID), made if missing."""
    return home.ensure_store_id()


def read_store_id(home: Home) -> str | None:
    """The results tree's id if it has one (nothing is made: for readers)."""
    try:
        return home.store_id_file.read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


LOST = "lost: the coordinator was restored or its index rebuilt while this run was {state}"
UNFINISHED = ("queued", "running")


def settle_unfinished(results_root: Path, why: str, *, index: Index | None = None) -> list[str]:
    """Finish as ``error`` the runs whose ``run.json`` is ``queued`` or ``running`` with no
    queue row in ``index`` (an imported run waiting for more files aside) (None: no queue at all, as after a rebuild or a restore), with
    ``why`` (``{state}`` becomes the state it was in); returns their ids. The file first, then
    the index's row. Nothing is published."""
    from hillab.records.writer import ResultsTree
    from hillab.sched.state import SchedState

    queued = (
        {q["run_id"] for q in SchedState(index).queue(("queued", "running", "done"))}
        if index
        else set()
    )
    tree = ResultsTree(results_root)
    out: list[str] = []
    for run_id in tree.run_ids():
        if run_id in queued:
            continue
        path = tree.run_dir(run_id) / "run.json"
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if not any(f'"{s}"' in raw for s in UNFINISHED):  # most runs: no parsing
            continue
        try:
            run = tree.read_run(run_id)
        except Exception as e:
            log.warning("run %s: %s", run_id, e)
            continue
        if run.outcome not in UNFINISHED:
            continue
        if run.trigger == "import":
            continue  # open for more files: it has no queue row, and closes when idle
        state = run.outcome
        run.outcome = "error"
        run.message = why.replace("{state}", state)
        if run.finished_at is None:
            from hillab.util.timefmt import iso

            run.finished_at = iso()
        tree.write_run(run)
        if index is not None:
            index.upsert_run(run)
        log.warning("run %s: %s", run_id, run.message)
        out.append(run_id)
    return out


def claim_index(conn: Connection, store_id: str) -> None:
    """The index on ``conn`` belongs to ``store_id``: an index with no store id yet (fresh, or
    older than store ids) takes it; one of another results tree is refused
    (``StoreMismatch``), and so is one a rebuild left half built (``RebuildUnfinished``). An
    index with no tables yet is left alone."""
    from sqlalchemy import insert, select
    from sqlalchemy import inspect as sa_inspect

    from hillab.records.rebuild import REBUILDING
    from hillab.records.schema import meta_t
    from hillab.sched.writer_lock import (
        MISMATCH,
        REBUILD_UNFINISHED,
        RebuildUnfinished,
        StoreMismatch,
    )

    if not sa_inspect(conn).has_table(meta_t.name):
        return
    if conn.execute(select(meta_t.c.value).where(meta_t.c.key == REBUILDING)).first():
        raise RebuildUnfinished(REBUILD_UNFINISHED)
    have = conn.execute(select(meta_t.c.value).where(meta_t.c.key == "store_id")).scalar()
    if have is None:
        conn.execute(insert(meta_t).values(key="store_id", value=store_id))
    elif have != store_id:
        raise StoreMismatch(MISMATCH)


def rebuild_index(home: Home, *, why: str = LOST) -> tuple[Index, list[str]]:
    """``hillab index rebuild`` and ``report --rebuild-index`` (the caller holds the writer
    lock): runs left queued or running finished as ``error`` (the queue doesn't survive), then
    the index rebuilt from ``results/`` and ``audit/``, belonging to this home's results."""
    from hillab.records.index import Index

    settled = settle_unfinished(home.results, why)
    index = Index.rebuild(
        home.index_location,
        home.results,
        plugin_dirs={"audit": home.audit},
        store_id=home.ensure_store_id(),
    )
    return index, settled


def status(home: Home, index: Index, config: Config, daemon: Any = None) -> dict[str, Any]:
    """``GET /store`` and ``hillab store status``: the backend, schema version, store ids,
    counts and the mirror's state (the mirror plug-in's; ``daemon``: the running one, None:
    from the files)."""
    from hillab import plugins
    from hillab.records.migrations import schema_version

    return {
        "backend": index.engine.dialect.name,
        "schema_version": schema_version(index.engine),
        "store_id": index.store_id(),
        "results_store_id": read_store_id(home),
        "counts": index.counts(),
        "mirror": plugins.mirror_status(home, config, daemon),
    }


def on_start(daemon: Any) -> None:
    """At daemon start, after the index opens (with ``store``'s pool): the store id (an index
    of another results tree is refused) and runs lost by a restore or rebuild settled. The
    writer's advisory lock is ``WriterLock``'s; the mirror is its plug-in's."""
    from sqlalchemy.exc import SQLAlchemyError

    index = daemon.index
    try:
        with index._lock, index.engine.begin() as conn:
            claim_index(conn, daemon.home.ensure_store_id())
    except SQLAlchemyError as e:
        raise RuntimeError(f"the index's store id: {e}") from e
    settled = settle_unfinished(daemon.home.results, LOST, index=index)
    if settled:
        log.warning("%d runs lost by a restore or a rebuild finished as error", len(settled))
