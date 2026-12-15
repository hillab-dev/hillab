"""The audit log's index: an ``audit`` table in the daemon's database (decision 0016, section
6.2). The files are the truth; the table is refilled from them before each query (per file,
from where it stopped), so a deleted index rebuilds. Its own MetaData, on the index's engine.
"""

from __future__ import annotations

import json
import logging
import threading
import weakref
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Column,
    Index,
    MetaData,
    String,
    Table,
    Text,
    and_,
    delete,
    false,
    insert,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.sql.elements import ColumnElement

from jigworks.service.audit.chain import Problem, files, last_line, line_hash, lines, locked
from jigworks.service.audit.query import MAX_LIMIT, Filters, like, run_of, station_of

if TYPE_CHECKING:
    from jigworks.sched.daemon import Daemon

log = logging.getLogger("jigworks.service.audit")

metadata = MetaData()

audit_t = Table(
    "audit",
    metadata,
    Column("id", String, primary_key=True),
    Column("at", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("actor_kind", String),
    Column("actor_id", String),
    Column("actor_name", String),
    Column("subject_kind", String),
    Column("subject_id", String),
    Column("lab", String),
    Column("project", String),
    Column("outcome", String),
    Column("run", String),
    Column("station", String),
    Column("file", String, nullable=False),
    Column("line", Text, nullable=False),
    Index("ix_audit_at", "at"),
    Index("ix_audit_kind", "kind"),
)

# every lab an event is about (its ``lab`` and its ``labs`` detail): a lab-admin of any reads it
audit_lab_t = Table(
    "audit_lab",
    metadata,
    Column("id", String, nullable=False),
    Column("lab", String, nullable=False),
    Column("file", String, nullable=False),
    Index("ix_audit_lab_lab", "lab"),
    Index("ix_audit_lab_id", "id"),
)

# what has been read of each month file: its length, and the hash of the line ending there
audit_file_t = Table(
    "audit_file",
    metadata,
    Column("file", String, primary_key=True),
    Column("offset", BigInteger, nullable=False),
    Column("last", String),
)

Visible = tuple[tuple[str, ...] | None, tuple[str, ...] | None, bool]


class AuditStore:
    def __init__(self, engine: Engine, directory: Path):
        self.engine = engine
        self.dir = directory
        self._lock = threading.Lock()
        # an index's migrations made the tables already (this only checks); a scratch engine
        # (``audit`` commands with no index) gets them here
        metadata.create_all(engine)

    def clear(self) -> None:
        """Every row gone (``index rebuild``): the next ``refill`` reads every file again."""
        with self._lock, self.engine.begin() as c:
            for t in (audit_lab_t, audit_t, audit_file_t):
                c.execute(delete(t))

    # ------------------------------------------------------------------ refill
    def tails(self) -> dict[str, tuple[int, str | None]]:
        with self.engine.connect() as c:
            return {r.file: (int(r.offset), r.last) for r in c.execute(select(audit_file_t))}

    def refill(self) -> list[Problem]:
        """Index what the files gained since the last refill, checking the chain on the way.
        Returns where it doesn't hold (lines changed or cut under the index, a missing file)."""
        problems: list[Problem] = []
        if not self.dir.is_dir():
            return problems
        with self._lock, locked(self.dir, exclusive=False):
            known = self.tails()
            present = files(self.dir)
            names = {p.name for p in present}
            expected: str | None = None
            for i, path in enumerate(present):
                offset, last = known.get(path.name, (0, None))
                size = path.stat().st_size
                if offset:
                    if size < offset:
                        problems.append(
                            Problem(path.name, 0, f"cut: it had {offset} bytes, now {size}")
                        )
                        offset = 0
                    elif line_hash(last_line(path, offset) or b"") != last:
                        problems.append(Problem(path.name, 0, "lines already indexed changed"))
                        offset = 0
                    if not offset:
                        self._drop_file(path.name)
                if offset:
                    expected = last
                rows: list[dict[str, Any]] = []
                n_end = offset
                for n_end, raw in lines(path, offset):
                    rec = _parse(raw)
                    if rec is None:
                        problems.append(Problem(path.name, 0, f"not a JSON event before {n_end}"))
                        expected = line_hash(raw)
                        continue
                    first_ever = i == 0 and not rows and offset == 0
                    if not first_ever and rec.get("prev") != expected:
                        problems.append(
                            Problem(path.name, 0, f"chain broken at event {rec.get('id')}")
                        )
                    expected = line_hash(raw)
                    rows.append(_row(rec, path.name, raw))
                if rows or n_end != offset:
                    self._save(path.name, rows, n_end, expected)
            for name in sorted(set(known) - names):
                if not self._was_pruned(name):
                    problems.append(Problem(name, 0, "missing: indexed, but not pruned"))
                self._drop_file(name)
        return problems

    def forget(self, names: Iterable[str]) -> None:
        """Pruned files: their rows go."""
        with self._lock:
            for name in names:
                self._drop_file(name)

    def _drop_file(self, name: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(audit_t).where(audit_t.c.file == name))
            c.execute(delete(audit_lab_t).where(audit_lab_t.c.file == name))
            c.execute(delete(audit_file_t).where(audit_file_t.c.file == name))

    def _save(self, name: str, rows: list[dict[str, Any]], offset: int, last: str | None) -> None:
        with self.engine.begin() as c:
            if rows:
                ids = [r["id"] for r in rows]
                c.execute(delete(audit_t).where(audit_t.c.id.in_(ids)))
                c.execute(delete(audit_lab_t).where(audit_lab_t.c.id.in_(ids)))
                c.execute(
                    insert(audit_t), [{k: v for k, v in r.items() if k != "labs"} for r in rows]
                )
                lab_rows = [
                    {"id": r["id"], "lab": lab, "file": name} for r in rows for lab in r["labs"]
                ]
                if lab_rows:
                    c.execute(insert(audit_lab_t), lab_rows)
            done = c.execute(
                update(audit_file_t)
                .where(audit_file_t.c.file == name)
                .values(offset=offset, last=last)
            )
            if done.rowcount == 0:
                c.execute(insert(audit_file_t).values(file=name, offset=offset, last=last))

    def _was_pruned(self, name: str) -> bool:
        with self.engine.connect() as c:
            for (line,) in c.execute(
                select(audit_t.c.line).where(audit_t.c.kind == "audit.pruned")
            ):
                rec = _parse(line.encode())
                if rec and name in ((rec.get("details") or {}).get("files") or []):
                    return True
        return False

    # ------------------------------------------------------------------ queries
    def query(
        self,
        f: Filters,
        *,
        visible: Visible = (None, None, True),
        after: str | None = None,
        limit: int = 100,
        newest: bool = False,
    ) -> tuple[list[str], str | None]:
        """Matching lines, oldest first (``newest``: the newest ``limit``, newest first), and
        the id to continue ``after`` if there are more."""
        limit = max(1, min(limit, MAX_LIMIT))
        cond: list[ColumnElement[bool]] = []
        t = audit_t.c
        if f.since:
            cond.append(t.at >= f.since)
        if f.until:
            cond.append(t.at < f.until)
        if f.kind:
            cond.append(
                t.kind.like(like(f.kind), escape="\\") if "*" in f.kind else t.kind == f.kind
            )
        if f.actor:
            cond.append(or_(t.actor_id == f.actor, t.actor_name == f.actor))
        if f.lab:
            cond.append(_in_labs((f.lab,)))
        for col, value in (
            (t.run, f.run),
            (t.station, f.station),
            (t.project, f.project),
            (t.outcome, f.outcome),
        ):
            if value:
                cond.append(col == value)
        labs, projects, admin_only = visible
        if labs is not None or projects is not None or not admin_only:
            seen: list[ColumnElement[bool]] = [
                _in_labs(labs) if labs is not None else t.lab.is_not(None),
                t.project.in_(projects) if projects is not None else t.project.is_not(None),
            ]
            if admin_only:
                seen.append(and_(t.lab.is_(None), t.project.is_(None)))
            cond.append(or_(*seen) if seen else false())
        if after:
            cond.append(t.id < after if newest else t.id > after)
        q = (
            select(t.id, t.line)
            .where(and_(true(), *cond))
            .order_by(t.id.desc() if newest else t.id.asc())
            .limit(limit + 1)
        )
        with self.engine.connect() as c:
            got = list(c.execute(q))
        more = len(got) > limit
        got = got[:limit]
        return [r.line for r in got], (got[-1].id if more and got else None)


def _in_labs(labs: tuple[str, ...]) -> ColumnElement[bool]:
    """An event about one of these labs: its ``lab``, or any in its ``labs`` detail."""
    return or_(
        audit_t.c.lab.in_(labs),
        audit_t.c.id.in_(select(audit_lab_t.c.id).where(audit_lab_t.c.lab.in_(labs))),
    )


def _labs(rec: dict[str, Any]) -> list[str]:
    """Every lab an event is about: its ``lab`` and its ``labs`` detail."""
    out = {rec["lab"]} if isinstance(rec.get("lab"), str) and rec["lab"] else set()
    more = (rec.get("details") or {}).get("labs")
    if isinstance(more, list):
        out |= {x for x in more if isinstance(x, str) and x}
    return sorted(out)


def _parse(raw: bytes) -> dict[str, Any] | None:
    try:
        rec = json.loads(raw)
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None


def _row(rec: dict[str, Any], name: str, raw: bytes) -> dict[str, Any]:
    actor = rec.get("actor") or {}
    subject = rec.get("subject") or {}
    return {
        "id": str(rec.get("id")),
        "at": str(rec.get("at")),
        "kind": str(rec.get("kind")),
        "actor_kind": actor.get("kind"),
        "actor_id": actor.get("id"),
        "actor_name": actor.get("name"),
        "subject_kind": subject.get("kind"),
        "subject_id": subject.get("id"),
        "lab": rec.get("lab"),
        "project": rec.get("project"),
        "outcome": rec.get("outcome"),
        "run": run_of(rec),
        "station": station_of(rec),
        "file": name,
        "line": raw.decode("ascii", errors="replace"),
        "labs": _labs(rec),  # audit_lab's rows, not a column
    }


# One store per engine: the daemon's index, or a CLI's.
_stores: weakref.WeakKeyDictionary[Engine, AuditStore] = weakref.WeakKeyDictionary()
_stores_lock = threading.Lock()


def store_for(engine: Engine, directory: Path) -> AuditStore:
    with _stores_lock:
        s = _stores.get(engine)
        if s is None or s.dir != directory:
            s = AuditStore(engine, directory)
            _stores[engine] = s
        return s


def report(problems: list[Problem]) -> None:
    """A broken chain found while refilling: an ``audit.chain_broken`` event (best effort)."""
    if not problems:
        return
    from jigworks.service import audit

    for p in problems:
        log.warning("audit log: %s", p)
    audit.emit(
        "audit.chain_broken",
        actor=audit.SYSTEM,
        problems=[str(p) for p in problems[:50]],
        count=len(problems),
    )


# config fields that hold a secret, or may (decision 0016, section 6.1: never in the log)
SECRET_FIELDS = frozenset({"webhook_secret", "token", "client_secret"})
# (list, field): a secret-bearing field of each entry of a top-level list
SECRET_ENTRY_FIELDS = (("secrets", "value"), ("notify", "url"))
# the config digest's HMAC key: the daemon's own, never logged
DIGEST_KEY = "digest.key"


def digest_key(directory: Path) -> bytes:
    """The key the config digest's secret fields are HMACed with: ``<home>/audit/digest.key``
    (0600), made on first use. Private to the daemon's user, so nobody who reads the log can
    test a guess against a digest. Deleting it makes the next start a ``config.changed``."""
    import os
    import secrets

    path = directory / DIGEST_KEY
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for _ in range(2):
        try:
            key = path.read_bytes()
        except FileNotFoundError:
            pass
        else:
            if len(key) >= 32:
                return key
            path.unlink(missing_ok=True)  # cut short: a new one
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue  # made by someone else meanwhile: read theirs
        try:
            key = secrets.token_bytes(32)
            os.write(fd, key)
            os.fsync(fd)
        finally:
            os.close(fd)
        return key
    raise OSError(f"can't read or make the audit digest key {path}")


def _redact(value: Any, key: bytes) -> Any:
    """A secret-bearing field's value for the digest: an ``env:NAME`` reference stays (it's
    not the secret, and changing it is a change); a literal becomes its HMAC with the daemon's
    key, so swapping one literal for another is a change too, and nothing guessable is shown."""
    import hashlib
    import hmac

    if isinstance(value, str) and value.startswith("env:"):
        return value
    raw = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return "hmac-sha256:" + hmac.new(key, raw.encode(), hashlib.sha256).hexdigest()


def _without_secrets(value: Any, key: bytes) -> Any:
    if isinstance(value, dict):
        return {
            k: _redact(v, key) if k in SECRET_FIELDS and v is not None else _without_secrets(v, key)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_without_secrets(v, key) for v in value]
    return value


def config_digest(config: Any, key: bytes) -> str:
    """``audit.started``'s and ``config.changed``'s config digest. It shows no secret: a
    digest of a low-entropy literal (a webhook secret, a token) could be guessed offline, so
    secret-bearing fields are replaced by their HMAC with ``key`` (``digest_key``) first."""
    import hashlib

    data = _without_secrets(config.model_dump(mode="json", exclude_none=True), key)
    for name, field in SECRET_ENTRY_FIELDS:
        for entry in data.get(name) or []:
            if isinstance(entry, dict) and entry.get(field) is not None:
                entry[field] = _redact(entry[field], key)
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def daemon_started(daemon: Daemon) -> None:
    """At the daemon's start: check the chain's tail (refilling the index), note a changed
    config, prune old months and emit ``audit.started``."""
    import os

    from jigworks import __version__
    from jigworks.service import audit
    from jigworks.service.audit.prune import prune

    assert daemon.index is not None
    store = store_for(daemon.index.engine, daemon.home.audit)
    try:
        report(store.refill())
    except Exception as e:  # the index is a convenience: never stop the daemon over it
        log.warning("audit index: %s", e)
    config = daemon.config
    try:
        digest = config_digest(config, digest_key(daemon.home.audit))
    except OSError as e:  # no key: no digest, rather than one that could be guessed against
        log.warning("audit config digest: %s", e)
        digest = None
    try:
        lines_, _ = store.query(Filters(kind="audit.started"), newest=True, limit=1)
        before = (
            (_parse(lines_[0].encode()) or {}).get("details", {}).get("config") if lines_ else None
        )
    except Exception:
        before = None
    if before is not None and digest is not None and before != digest:
        audit.emit("config.changed", actor=audit.SYSTEM, before=before, after=digest)
    try:
        prune(daemon.home.audit, config.audit.keep_days, store=store)
    except Exception as e:
        log.warning("pruning the audit log: %s", e)
    audit.emit(
        "audit.started",
        actor=audit.SYSTEM,
        version=__version__,
        pid=os.getpid(),
        config=digest,
    )


def daemon_store(daemon: Any) -> AuditStore:
    """The daemon's store, refilled (reports a broken chain)."""
    store = store_for(daemon.index.engine, daemon.home.audit)
    report(store.refill())
    return store
