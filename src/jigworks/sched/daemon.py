"""``jigworks daemon``: the queue, scheduler, workers, poller and a local API on a Unix socket.

The daemon is the only writer to the index while it runs (it holds ``writer.lock``); a
``jigworks run`` while it's up submits to it instead of driving hardware itself.
"""

from __future__ import annotations

import fcntl
import logging
import os
import re
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jigworks.git.mirror import GitError, Mirror
from jigworks.home import Config, Home
from jigworks.plan.compile import Filters
from jigworks.records.index import Index
from jigworks.records.models import RunRecord
from jigworks.records.writer import ResultsTree
from jigworks.remote import protocol
from jigworks.remote.client import unix_url
from jigworks.remote.registry import AgentState
from jigworks.sched.engine import PRIORITY_VALUE, Engine, RunError, RunRequest
from jigworks.sched.health import HealthKeeper
from jigworks.sched.operator import OperatorError
from jigworks.sched.stations import StationBook
from jigworks.service import fairshare, ops
from jigworks.service import store as store_hooks
from jigworks.service.audit.sink import status as audit_status
from jigworks.service.auth.policy import UNSET
from jigworks.station.inventory import Inventory
from jigworks.util.ids import new_id
from jigworks.util.timefmt import parse_duration

log = logging.getLogger("jigworks.daemon")


class WriterBusy(Exception):
    pass


class StoreMismatch(WriterBusy):
    """The index belongs to another results tree (decision 0017, section 2.4)."""


class RebuildUnfinished(WriterBusy):
    """The index has ``meta.rebuilding``: a rebuild stopped half way (decision 0017, 2.8)."""


REBUILD_UNFINISHED = "a rebuild of the index didn't finish: run `jigworks index rebuild`"


class StoreUnavailable(WriterBusy):
    """The database didn't answer within ``store.connect_wait``."""


MISMATCH = (
    "this index belongs to another results tree: rebuild it or point JIGWORKS_INDEX_URL elsewhere"
)
# The session advisory lock the writer holds on PostgreSQL ("jiwr" in ASCII), with the hash of
# the schema as its second key: one writer per database (decision 0017, section 2.5).
WRITER_LOCK_KEY = 0x6A697772
# the daemon checks that lock this often, on a connection with TCP keepalives; a session lock
# needs a session of its own: PgBouncer in transaction mode can't keep one
LOCK_CHECK_S = 30.0
PG_KEEPALIVES = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}
LOCK_HELD = (
    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() "
    "AND granted AND objsubid = 2 AND classid::bigint = :k"
)


class ApprovalError(Exception):
    pass


class ApprovalForbidden(ApprovalError):
    """The caller may not act for the commit's project (decision 0014)."""


def _forge_actor(provider: str, login: str, author_id: int | str | None) -> Any:
    """A PR comment's author as an audit actor, by the forge's immutable id when there is one
    (decision 0016, section 4.3)."""
    from jigworks.principal import forge_actor

    return forge_actor(provider, login, author_id=author_id)


class WriterLock:
    """Exactly one writer to the index per home: the daemon or a daemon-less ``jigworks run``.

    On PostgreSQL also one per database: a session advisory lock on a connection of its own,
    held until ``release``, so a restored and an old coordinator can't both write one database.
    The daemon waits up to ``store.connect_wait`` for the database (``connect_wait``; None: the
    home's config for the daemon, no wait for commands). Unless ``check_store`` is False
    (``index rebuild``), an index of another results tree is refused (``StoreMismatch``); one
    with no store id yet takes this home's."""

    def __init__(self, home: Home, *, connect_wait: float | None = None):
        self.home = home
        self.path = home.root / "writer.lock"
        self.fd: int | None = None
        self.connect_wait = connect_wait
        self._db: Any = None  # the connection holding the advisory lock
        self._engine: Any = None
        self.lost: str | None = None  # why the database lock was lost (the daemon then stops)
        self._watch_stop = threading.Event()
        self._watcher: threading.Thread | None = None

    def acquire(self, who: str, *, check_store: bool = True) -> WriterLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            holder = os.read(fd, 200).decode(errors="replace").strip()
            os.close(fd)
            raise WriterBusy(
                f"another Jigworks process is writing to this home ({holder or 'unknown'})"
            ) from None
        os.ftruncate(fd, 0)
        os.write(fd, f"{who} pid {os.getpid()}".encode())
        self.fd = fd
        try:
            try:
                location = self.home.index_location
            except ValueError as e:
                raise WriterBusy(str(e)) from None
            from jigworks.records.index import is_db_url

            if is_db_url(location) and str(location).startswith("postgresql"):
                self._lock_database(str(location), who)
            if check_store:
                self._check_store(location)
        except BaseException:
            self.release()
            raise
        return self

    def _wait_s(self, who: str) -> float:
        if self.connect_wait is not None:
            return self.connect_wait
        if who != "daemon":
            return 0.0
        try:
            return parse_duration(self.home.config().store.connect_wait)
        except Exception:
            return 60.0

    def _lock_database(self, url: str, who: str) -> None:
        from sqlalchemy import create_engine, text
        from sqlalchemy.exc import OperationalError
        from sqlalchemy.pool import NullPool

        # TCP keepalives: a dead server or a cut link is noticed in about a minute, not hours
        engine = create_engine(url, poolclass=NullPool, connect_args=PG_KEEPALIVES)
        deadline = time.monotonic() + self._wait_s(who)
        while True:
            try:
                conn = engine.connect()
                break
            except OperationalError as e:
                left = deadline - time.monotonic()
                if left <= 0:
                    engine.dispose()
                    raise StoreUnavailable(
                        f"can't reach the database: {str(e).splitlines()[0]}"
                    ) from None
                log.warning("waiting for the database (%.0fs left): %s", left, e)
                time.sleep(min(2.0, left))
        got = conn.execute(
            text("SELECT pg_try_advisory_lock(:k, hashtext(coalesce(current_schema(), '')))"),
            {"k": WRITER_LOCK_KEY},
        ).scalar()
        conn.commit()  # a session lock: it outlives the transaction
        if not got:
            conn.close()
            engine.dispose()
            raise WriterBusy("another coordinator writes to this database")
        self._db, self._engine = conn, engine

    def check(self) -> str | None:
        """Why the database's writer lock is gone (its connection dropped, or the session lock
        not held any more), or None. Nothing to check without one (SQLite)."""
        from sqlalchemy import text

        db = self._db
        if db is None:
            return None
        try:
            held = db.execute(text(LOCK_HELD), {"k": WRITER_LOCK_KEY}).scalar()
            db.commit()
        except Exception as e:
            return f"the writer's database connection is gone: {str(e).splitlines()[0]}"
        if not held:
            return "the writer's advisory lock on the database is no longer held"
        return None

    def watch(self, stop: threading.Event, interval: float = LOCK_CHECK_S) -> None:
        """Check the database lock every ``interval``; if it's lost, log it loudly, set
        ``lost`` and ``stop`` (the daemon stops and exits non-zero: systemd restarts it, and it
        takes the lock again or refuses). Nothing to watch without a database lock."""
        if self._db is None or self._watcher is not None:
            return

        def loop() -> None:
            while not self._watch_stop.wait(interval):
                why = self.check()
                if why is not None:
                    self.lost = why
                    log.critical("%s: stopping, another coordinator may write now", why)
                    stop.set()
                    return

        self._watch_stop.clear()
        self._watcher = threading.Thread(target=loop, name="writer-lock", daemon=True)
        self._watcher.start()

    def _check_store(self, location: Path | str) -> None:
        """Refuse an index of another results tree; give one with none this home's id."""
        from sqlalchemy import create_engine
        from sqlalchemy.pool import NullPool

        from jigworks.service import store

        if self._db is not None:
            store.claim_index(self._db, self.home.ensure_store_id())
            self._db.commit()
            return
        from jigworks.records.index import is_db_url

        if not is_db_url(location) and not Path(location).exists():
            return  # a fresh index: the daemon's start gives it this home's id
        url = str(location) if is_db_url(location) else f"sqlite:///{location}"
        engine = create_engine(url, poolclass=NullPool)
        try:
            with engine.begin() as conn:
                store.claim_index(conn, self.home.ensure_store_id())
        finally:
            engine.dispose()

    def release(self) -> None:
        self._watch_stop.set()
        if self._watcher is not None and self._watcher is not threading.current_thread():
            self._watcher.join(timeout=10)
        self._watcher = None
        if self._db is not None:
            try:
                self._db.close()  # the session ends: its advisory lock goes with it
            except Exception as e:
                log.warning("closing the writer's database connection: %s", e)
            self._db = None
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None


@dataclass
class EventLog:
    events: list[dict[str, Any]] = field(default_factory=list)
    done: bool = False
    cond: threading.Condition = field(default_factory=threading.Condition)

    def add(self, kind: str, data: dict[str, Any]) -> None:
        with self.cond:
            self.events.append({"seq": len(self.events), "kind": kind, "data": data})
            if kind == "run_finished":
                self.done = True
            self.cond.notify_all()

    def since(self, after: int, wait: float) -> tuple[list[dict[str, Any]], bool]:
        deadline = time.monotonic() + wait
        with self.cond:
            while len(self.events) <= after and not self.done:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.cond.wait(remaining)
            return self.events[after:], self.done


def request_to_json(req: RunRequest, **extra: Any) -> dict[str, Any]:
    f = req.filters
    return {
        "plan_root": str(req.plan_root) if req.plan_root else None,
        "event": req.event,
        "filters": {
            "tests": f.tests,
            "variants": f.variants,
            "kinds": f.kinds,
            "targets": f.targets,
            "builds_only": f.builds_only,
        },
        "station": req.station,
        "trigger": req.trigger,
        "priority": req.priority,
        "repo": req.repo,
        "ref": req.ref,
        "commit": req.commit,
        "requested_by": req.requested_by,
        # No seed (repro sets it inside the daemon) and no trust fields: clients never choose a run's trust; the daemon sets it (D17).
        **extra,
    }


def request_from_json(d: dict[str, Any], plan_root: Path) -> RunRequest:
    return RunRequest(
        plan_root=plan_root,
        event=d.get("event") or "manual",
        filters=Filters(**(d.get("filters") or {})),
        station=d.get("station"),
        trigger=d.get("trigger") or "api",
        priority=d.get("priority") or "interactive",
        repo=d.get("repo"),
        ref=d.get("ref"),
        commit=d.get("commit"),
        requested_by=d.get("requested_by"),
        trust=d.get("trust") or "trusted",
        pr=d.get("pr"),
        author=d.get("author"),
        approval=d.get("approval"),
        baseline_run=d.get("baseline_run"),
        seed=d.get("seed"),
        environments=d.get("environments"),
        base_ref=d.get("base_ref"),
    )


class Daemon:
    def __init__(
        self,
        home: Home,
        config: Config,
        inventory: Inventory | None,
        *,
        max_runs: int = 4,
        poll: bool = True,
    ):
        self.home = home.ensure()
        self.config = config
        self.inventory = inventory
        self.max_runs = max_runs
        self.poll_enabled = poll
        self.index: Index | None = None
        self.writer = WriterLock(home, connect_wait=parse_duration(config.store.connect_wait))
        self.stop_event = threading.Event()
        self.logs: dict[str, EventLog] = {}
        self.running: dict[str, threading.Thread] = {}
        self.engines: dict[str, Engine] = {}
        self.stations: StationBook | None = None
        self.health: HealthKeeper | None = None
        self._lock = threading.Lock()
        self._servers: list[Any] = []
        self._next_poll: dict[str, float] = {}
        self.schedule_tick_s = 20.0
        self.publish_http: Any = None  # tests replay recorded forge/chat responses here
        self._approve_lock = threading.Lock()
        self._interactive: dict[str, str] = {}  # interactive lease id -> station
        self.lease_sweep_s = 5.0
        self._threads: list[threading.Thread] = []
        # Remote agents (M5): their stations live in <home>/agents/*.yaml inventory files.
        if self.inventory is None:
            self.inventory = Inventory()
        self.agents: dict[str, AgentState] = {}
        self._agent_owners: dict[str, dict[str, Any]] = {}  # agent name -> its token's id, lists
        self._tunnel_openers: dict[str, str] = {}  # agent name -> the token that opened it
        from jigworks.remote.tunnel import TunnelHub

        self.tunnels = TunnelHub()  # agents that dial out (D39)
        from jigworks.service.workers.grants import Grants

        self.grants = Grants()  # attempts' tokens for the station proxy (decision 0015)
        # people's sessions and secrets for trusted runs (decision 0016)
        from jigworks.service.auth.sessions import SessionStore
        from jigworks.service.secrets import Broker

        self.sessions: SessionStore | None = SessionStore(self) if config.auth else None
        self.secrets: Broker = Broker(config, self.home)
        self.agents_dir = self.home.root / "agents"
        self._load_agent_files()

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self.writer.acquire("daemon")
        self.writer.watch(self.stop_event)  # PostgreSQL: the lock lost stops the daemon
        from jigworks.service.auth.roles import token_warnings

        for w in token_warnings(self.config, self.home.tokens):
            log.warning("tokens: %s", w)
        if self.config.audit.enabled:
            from jigworks.service import audit
            from jigworks.service.audit.sink import open_sink

            self._audit_sink = open_sink(self.home, self.config)
            audit.install(self._audit_sink)
        self.index = Index(
            self.home.index_location,
            pool_size=self.config.store.pool_size,
            max_overflow=self.config.store.max_overflow,
        )
        # the writer's advisory lock, the store id, lost runs, the mirror (stream S)
        store_hooks.on_start(self)
        if self.config.audit.enabled:
            from jigworks.service.audit.store import daemon_started

            daemon_started(self)  # the chain's tail checked, old months pruned, audit.started
        from jigworks.service.secrets.leftovers import recover

        recover(self.home, self.config)  # before anything serves or reruns them (0016, 5.3)
        store_hooks.on_ready(self)  # the mirror: only once leftovers are redacted
        n = self.index.requeue_running()
        if n:
            log.info("requeued %d runs left running by a previous daemon", n)
        h = self.config.health
        self.stations = StationBook(
            self.inventory,
            self.home.locks,
            ResultsTree(self.home.results),
            ewma_alpha=h.ewma_alpha,
            quarantine_threshold=h.quarantine_threshold,
            quarantine_min_jobs=h.quarantine_min_jobs,
            persist=self.index.save_station,
            record_event=self.index.station_event,
            initial=self.index.station_states(),
        )
        self.stations.reachable = self.agent_reachable
        self.stations.free_elsewhere = self.agent_free
        fairshare.attach(self)
        self.health = HealthKeeper(
            self.stations,
            self.inventory,
            self.home,
            self.config.health,
            on_quarantine=lambda sid, detail: self.publisher().quarantined(sid, detail),
            reachable=self.agent_reachable,
        ).start()
        self._start_server()
        for target, name in (
            (self._dispatch_loop, "dispatch"),
            (self._lease_sweeper, "leases"),
            (self._poll_loop, "poller"),
            (self._schedule_loop, "schedule"),
            (self._agent_watch, "agents"),
        ):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        ops.ready(self)

    def stop(self) -> None:
        ops.stopping(self)
        self.stop_event.set()
        for eng in list(self.engines.values()):
            eng.cancel()
        with self._lock:
            threads = list(self.running.values())
        for t in threads:
            if t.ident is not None:  # started
                t.join(timeout=60)
        if self.health is not None:
            self.health.stop()
        store_hooks.on_stop(self)
        for server in self._servers:
            server.should_exit = True
        self.home.socket.unlink(missing_ok=True)
        if getattr(self, "_audit_sink", None) is not None:
            from jigworks.service import audit

            audit.uninstall(self._audit_sink)
        self.writer.release()

    def serve_forever(self) -> None:
        self.start()
        try:
            while not self.stop_event.wait(0.5):
                pass
        finally:
            self.stop()

    # ------------------------------------------------------------------ API
    def submit(self, body: dict[str, Any], *, principal: Any = None) -> str:
        """Queue a run. ``principal``: who asked (decision 0016), for the audit log; runs the
        daemon starts itself (polls, schedules, approvals) aren't audited here."""
        assert self.index is not None
        run_id = new_id("run")
        priority = body.get("priority") or "interactive"
        # The event log and the placeholder record exist before the run is queued: the dispatch
        # loop may claim it at once, and a log created after that would be one nobody writes to
        # (clients following it never saw the run finish), a placeholder written after it would
        # overwrite the running run's record.
        with self._lock:
            self.logs.setdefault(run_id, EventLog())
        # A placeholder run record so `status` shows it before it starts.
        ResultsTree(self.home.results).write_run(
            RunRecord(
                run_id=run_id,
                project=body.get("project") or "?",
                repo=body.get("repo") or body.get("plan_root"),
                ref=body.get("ref"),
                event=body.get("event") or "manual",
                trigger=body.get("trigger") or "api",
                requested_by=body.get("requested_by"),
                priority=priority,
                outcome="queued",
                trust=body.get("trust") or "trusted",
                pr=body.get("pr"),
                author=body.get("author"),
            )
        )
        self.index.enqueue(
            run_id,
            PRIORITY_VALUE.get(priority, 50),
            body,
            project=self.config.project_of(body.get("repo")),
        )
        if principal is not None or body.get("trigger") not in ("poller", "schedule", "approval"):
            from jigworks.principal import local
            from jigworks.service import audit

            audit.emit(
                "run.submitted",
                # never from requested_by: that's the client's say-so
                actor=principal or local(),
                subject=audit.Subject("run", run_id),
                project=self.config.project_of(body.get("repo")),
                repo=body.get("repo"),
                ref=body.get("ref"),
                commit=body.get("commit"),
                event=body.get("event") or "manual",
                trigger=body.get("trigger") or "api",
            )
        return run_id

    # ------------------------------------------------------------------ remote agents
    def _load_agent_files(self) -> None:
        """Stations of agents registered before a restart: usable once they re-register."""
        assert self.inventory is not None
        for f in sorted(self.agents_dir.glob("*--*.yaml")):
            try:
                part = Inventory.load(f)
            except Exception as e:
                log.warning("ignoring %s: %s", f, e)
                continue
            for st in part.stations:
                assert st.agent is not None
                a = self.agents.setdefault(st.agent.name, AgentState(st.agent.name, st.agent.url))
                a.stations.append(st.qualified_id)
                if f not in a.files:
                    a.files.append(f)
            self.inventory.stations += part.stations
            self.inventory.sources += part.sources
        from jigworks.remote.registry import read_owners

        # which token owns each agent name; applied when the agent (re-)registers
        self._agent_owners = read_owners(self.agents_dir)
        for name, a in self.agents.items():
            self._own(a, self._agent_owners.get(name))

    @staticmethod
    def _own(a: AgentState, owner: dict[str, Any] | None) -> None:
        if owner is not None:
            a.token_id = owner.get("token")
            a.token_labs = owner.get("labs")
            a.token_projects = owner.get("projects")

    def claim_tunnel(self, name: str, token_id: str) -> str | None:
        """Why ``token_id`` may not open agent ``name``'s tunnel, or None (and it's recorded as
        the tunnel's opener): the name belongs to the token that first registered it."""
        with self._lock:
            owner = self._owner_token(name)
            if owner not in (None, token_id):
                return f"agent {name} is registered with another token"
            if owner is None and self._known(name):
                return self._adopt_hint(name)
            self._tunnel_openers[name] = token_id
        return None

    def _owner_token(self, name: str) -> str | None:
        a = self.agents.get(name)
        return a.token_id if a is not None else self._agent_owners.get(name, {}).get("token")

    def _known(self, name: str) -> bool:
        """This coordinator has seen the name: a live (or remembered) registration, its stations'
        inventory files, its host profile or its ``.known`` mark (R-S1)."""
        from jigworks.remote.registry import known_on_disk

        return name in self.agents or known_on_disk(self.agents_dir, name)

    @staticmethod
    def _adopt_hint(name: str) -> str:
        return (
            f"agent {name} is known to this coordinator but bound to no token (registered before "
            "agent names had owners, or over the Unix socket): no token may take it over. On "
            f"the coordinator, run `jigworks agent adopt {name} --token <its token's name or id>`"
        )

    def adopt_agent(self, name: str, token_ref: str, actor: Any = None) -> dict[str, Any]:
        """Bind agent ``name`` to a token (``jigworks agent adopt``): its owner record is written
        and only that token may register the name from then on. Audited (required) first."""
        from jigworks.api.tokens import TokenStore
        from jigworks.principal import local
        from jigworks.remote.registry import adopt_check, find_token, write_owner_record
        from jigworks.service import audit

        entry = find_token(TokenStore(self.home.tokens).list(), token_ref)
        with self._lock:
            current = {"token": self._owner_token(name)}
            owner = adopt_check(name, entry, current)
            audit.emit(
                "agent.adopted",
                actor=actor or local(),
                subject=audit.Subject("agent", name),
                owner=owner["token"],
                token_name=entry.name,
                labs=owner["labs"],
                projects=owner["projects"],
            )
            write_owner_record(self.agents_dir, name, owner)
            self._agent_owners[name] = owner
            a = self.agents.get(name)
            if a is not None:
                self._own(a, owner)
        return {"agent": name, **owner}

    def disown_agent(self, name: str, actor: Any = None) -> dict[str, Any]:
        """Unbind agent ``name`` from its token (``jigworks agent disown``): no token may then
        register it until it's adopted again. Audited (required) first."""
        from jigworks.principal import local
        from jigworks.remote.registry import remove_owner
        from jigworks.service import audit

        with self._lock:
            held = self._owner_token(name)
            if held is None:
                raise ValueError(f"agent {name} is bound to no token")
            audit.emit(
                "agent.disowned",
                actor=actor or local(),
                subject=audit.Subject("agent", name),
                owner=held,
            )
            remove_owner(self.agents_dir, name)
            self._agent_owners.pop(name, None)
            self._tunnel_openers.pop(name, None)
            a = self.agents.get(name)
            if a is not None:
                a.token_id = a.token_labs = a.token_projects = None
        return {"agent": name, "owner": held}

    def register_agent(self, body: dict[str, Any], principal: Any = None) -> dict[str, Any]:
        """An agent's registration, repeated every few seconds as its heartbeat.
        ``principal``: the token it registered with (None or local: the Unix socket). The first
        token to register a new name owns it: another token's registration of it is refused
        (ValueError), and a restricted token's agent takes only its projects' jobs. A name
        known here with no owner is refused to every token until ``adopt_agent``."""
        from jigworks.remote.registry import (
            mark_known,
            stations_digest,
            write_agent_inventory,
            write_owner_record,
        )

        assert self.inventory is not None
        from jigworks.remote.protocol import PROTOCOL_VERSION

        if int(body.get("protocol") or 1) != PROTOCOL_VERSION:
            raise ValueError(
                f"agent {body['name']} speaks protocol {body.get('protocol')}, this daemon "
                f"{PROTOCOL_VERSION}: run the same jigworks version on both"
            )
        name = body["name"]
        if body["url"] == "tunnel":
            url = self.tunnels.url(name)
            if url is None:
                raise ValueError(f"agent {name}: its tunnel to this daemon isn't connected (yet)")
            tok_id = (
                None if principal is None or getattr(principal, "local", False) else (principal.id)
            )
            opener = self._tunnel_openers.get(name)
            if tok_id is not None and opener != tok_id:
                raise ValueError(f"agent {name}: its tunnel was opened with another token")
            body = {**body, "url": url, "tunnel": True}
        now = time.monotonic()
        # the token it registers with; None over the Unix socket (as before)
        tok: Any = None if principal is None or getattr(principal, "local", False) else principal
        with self._lock:
            a = self.agents.get(name)
            owner = self._owner_token(name)
            if tok is not None and owner not in (None, tok.id):
                raise ValueError(
                    f"agent {name} is registered with another token: give this agent another "
                    f"name, or on the coordinator run `jigworks agent disown {name}` and then "
                    f"`jigworks agent adopt {name} --token <the new token>`"
                )
            # a name seen before with no owner (an agent from before owners were kept, or one
            # registered over the Unix socket) is adopted by an operator, never claimed (R-S1)
            if tok is not None and owner is None and self._known(name):
                raise ValueError(self._adopt_hint(name))
            if tok is not None and owner is None:
                # a new name: the first token to register it owns it, from before anything
                # about it is written (a registration that fails half-way still leaves it owned)
                labs, projects = tok.labs, tok.projects
                self._agent_owners[name] = {
                    "token": tok.id,
                    "labs": list(labs) if labs is not None else None,
                    "projects": list(projects) if projects is not None else None,
                }
                write_owner_record(self.agents_dir, name, self._agent_owners[name])
            stations = sorted(f"{s.get('lab')}/{s['id']}" for s in body.get("stations") or [])
            digest = stations_digest(body)
            changed = (
                a is None
                or a.url != body["url"]
                or sorted(a.stations) != stations
                or a.key != body["key"]
                # an edit on the agent's host (labels, ports, power wiring): the scheduler
                # matches on these, so the coordinator's copy must follow
                or a.digest != digest
            )
            if changed:
                local = {s.qualified_id for s in self.inventory.stations if s.agent is None}
                clash = sorted(set(stations) & local)
                if clash:
                    raise ValueError(
                        f"agent {name}: stations already served by this host: {', '.join(clash)}"
                    )
                others = {sid for n, o in self.agents.items() if n != name for sid in o.stations}
                clash = sorted(set(stations) & others)
                if clash:
                    raise ValueError(
                        f"agent {name}: stations already served by another agent: {', '.join(clash)}"
                    )
                files, ids = write_agent_inventory(self.agents_dir, body)
                fresh = Inventory.load_many(files) if files else Inventory()
                old_files = {str(f) for f in (a.files if a else [])}
                self.inventory.stations[:] = [
                    s
                    for s in self.inventory.stations
                    if not (s.agent is not None and s.agent.name == name)
                ] + fresh.stations
                self.inventory.sources[:] = [
                    s for s in self.inventory.sources if s not in old_files
                ] + fresh.sources
                if a is None:
                    a = AgentState(name, body["url"])
                    self._own(a, self._agent_owners.get(name))
                    self.agents[name] = a
                a.url, a.stations, a.files, a.digest = body["url"], ids, files, digest
                a.tunnel = bool(body.get("tunnel"))
                added = [
                    sid for sid in ids if self.stations is None or sid not in self.stations.info
                ]
                if self.stations is not None:
                    for sid in ids:
                        self.stations.add(sid)
                if added:
                    from jigworks.service import audit

                    for sid in added:
                        audit.emit(
                            "station.added",
                            actor=audit.SYSTEM,
                            subject=audit.Subject("station", sid),
                            lab=sid.split("/", 1)[0] if "/" in sid else None,
                            agent=name,
                        )
                log.info(
                    "agent %s registered from %s: %s", name, a.url, ", ".join(ids) or "no stations"
                )
            assert a is not None
            mark_known(self.agents_dir, name)
            a.busy = list(body.get("busy") or [])
            profile = body.get("profile") or {}
            if profile and profile != a.profile:
                from jigworks.remote.registry import write_profile

                write_profile(self.agents_dir, name, profile)
                a.profile = profile
            a.key = body["key"]
            a.version = body.get("version", "")
            if list(body.get("builds") or []) != a.builds:
                log.info("agent %s builds: %s", name, ", ".join(body.get("builds") or []) or "none")
            a.builds = list(body.get("builds") or [])
            a.holds = list(body.get("holds") or [])
            if list(body.get("runs") or []) != a.runs:
                log.info("agent %s runs: %s", name, ", ".join(body.get("runs") or []) or "none")
            a.runs = list(body.get("runs") or [])
            a.sandbox = body.get("sandbox") or None
            a.untrusted_only = bool(body.get("untrusted_only")) and a.sandbox is not None
            # it takes secrets for trusted attempts (decision 0016): never if untrusted-only
            a.secrets = bool(body.get("secrets")) and not a.untrusted_only
            a.last_seen = now
            back = a.lost
            a.lost = False
        if back:
            log.info("agent %s is back", name)
            if self.stations is not None:
                for sid in a.stations:
                    # suspect stations get a canary from the health loop now the agent answers
                    self.stations.note(sid, "agent_back", f"agent {name} reachable again")
        return {"ok": True, "stations": a.stations}

    def build_agents(self, project: Any = UNSET) -> list[Any]:
        """Connected agents that run jobs, for the engine: builds (decision 0011), tests and
        simulations (workers, decision 0015). ``project``: the run's (None: a local
        directory's); an agent whose token is restricted gets only runs it may act for."""
        from jigworks.remote.registry import Worker

        with self._lock:
            return [
                Worker(
                    a.name,
                    a.url,
                    a.key,
                    list(a.builds),
                    list(a.holds),
                    list(a.runs),
                    a.sandbox,
                    a.untrusted_only,
                    secrets=a.secrets,
                    # a lab-restricted token's worker: tests on those labs' stations only
                    labs=list(a.token_labs)
                    if a.token_id is not None and a.token_labs is not None
                    else None,
                )
                for a in self.agents.values()
                if (a.builds or a.runs)
                and a.link() == "ok"
                and (project is UNSET or a.takes_project(project, self.config))
            ]

    def agent_free(self, sid: str) -> bool:
        """False while something on the agent's own host holds the station's lock."""
        assert self.inventory is not None
        try:
            st = self.inventory.get(sid)
        except KeyError:
            return True
        if st.agent is None:
            return True
        a = self.agents.get(st.agent.name)
        return a is None or sid not in a.busy

    def agent_reachable(self, sid: str) -> bool:
        assert self.inventory is not None
        try:
            st = self.inventory.get(sid)
        except KeyError:
            return False
        if st.agent is None:
            return True
        a = self.agents.get(st.agent.name)
        # An agent named in a static inventory file never registers: no heartbeats to judge by.
        return a is None or a.link() == "ok"

    def _agent_watch(self) -> None:
        """D19: an agent silent for protocol.LOST_S makes its free stations suspect."""
        while not self.stop_event.wait(1.0):
            for a in list(self.agents.values()):
                if a.lost or a.link() == "ok":
                    continue
                a.lost = True
                log.warning(
                    "agent %s: no heartbeat for %.0fs: its stations are suspect",
                    a.name,
                    protocol.LOST_S,
                )
                if self.stations is None:
                    continue
                for sid in a.stations:
                    if sid in self.stations.info:
                        self.stations.set_state(
                            sid, "station_diagnosis", f"agent {a.name} unreachable"
                        )

    def status(self) -> dict[str, Any]:
        assert self.index is not None and self.stations is not None
        queue = self.index.queue()
        count: dict[str, dict[str, int]] = {"running": {}, "queued": {}}
        for q in queue:
            q["project"] = fairshare.row_project(self.config, q)
            if q["state"] in count:
                by = count[q["state"]]
                by[q["project"]] = by.get(q["project"], 0) + 1
        fair = self.stations.fair or fairshare.FairShare(self.config)
        return {
            "queue": queue,
            "running": sorted(self.running),
            "stations": {
                sid: {"state": i.state, "health": round(i.health, 3), "owner": i.owner}
                for sid, i in self.stations.info.items()
            },
            "leases": self.index.active_leases(),
            "agents": {n: a.to_json() for n, a in sorted(self.agents.items())},
            "audit": audit_status(self.home),
            "share": fair.snapshot(count["running"], count["queued"]),
        }

    def requalify(self, station: str, *, principal: Any = None) -> dict[str, Any]:
        assert self.stations is not None and self.health is not None and self.inventory is not None
        sid = self.inventory.get(station).qualified_id
        if not self.stations.acquire(
            sid,
            "requalify",
            allow_states={"ready", "suspect", "quarantined", "drained", "leased"},
            lease=False,
        ):
            return {"ok": False, "message": f"{sid} is busy"}
        try:
            res = self.health.requalify(sid)
        finally:
            self.stations.release(sid)
        from jigworks.principal import local
        from jigworks.service import audit

        audit.emit(
            "station.requalified",
            actor=principal or local(),
            subject=audit.Subject("station", sid),
            lab=self.station_lab(sid),
            outcome="ok" if res.ok else "error",
            state=self.stations.state(sid),
            cycles=len(res.cycles),
        )
        return {
            "ok": res.ok,
            "state": self.stations.state(sid),
            "cycles": [{"ok": c.ok, "message": c.message} for c in res.cycles],
        }

    # ------------------------------------------------------------------ operator commands
    def drain(
        self, station: str, *, by: str, reason: str = "", principal: Any = None
    ) -> dict[str, Any]:
        from jigworks.principal import local
        from jigworks.service import audit

        assert self.stations is not None and self.inventory is not None
        sid = self.inventory.get(station).qualified_id
        # required, before the change: if it can't be recorded, the station isn't drained
        audit.emit(
            "station.drained",
            actor=principal or local(by),
            subject=audit.Subject("station", sid),
            lab=self.station_lab(sid),
            reason=reason,
            by=by,
        )
        state = self.stations.drain(sid, f"drained by {by}" + (f": {reason}" if reason else ""))
        pending = self.stations.info[sid].drain_pending is not None
        return {"station": sid, "state": state, "pending": pending}

    def undrain(self, station: str, *, by: str, principal: Any = None) -> dict[str, Any]:
        from jigworks.principal import local
        from jigworks.service import audit

        assert self.stations is not None and self.inventory is not None
        sid = self.inventory.get(station).qualified_id
        if self.stations.state(sid) != "drained" and self.stations.info[sid].drain_pending is None:
            raise OperatorError(f"{sid} is {self.stations.state(sid)}, not drained")
        # required, before the change
        audit.emit(
            "station.returned",
            actor=principal or local(by),
            subject=audit.Subject("station", sid),
            lab=self.station_lab(sid),
            by=by,
        )
        return {"station": sid, "state": self.stations.undrain(sid, f"returned by {by}")}

    def lease_start(
        self,
        selector: str,
        *,
        by: str,
        seconds: float,
        labs: list[str] | None = None,
        principal: Any = None,
    ) -> dict[str, Any]:
        """Lease a station to a person (``jigworks lab lease``) for up to ``seconds``."""
        from jigworks.sched.operator import take

        assert self.stations is not None and self.inventory is not None
        assert self.index is not None
        taken = take(self.stations, self.inventory, selector, f"lease:{by}", labs)
        lid = self.index.grant_lease(f"interactive:{by}", [taken.sid], by, ttl_s=seconds)
        with self._lock:
            self._interactive[lid] = taken.sid
        log.info("station %s leased to %s for %.0fs (lease %s)", taken.sid, by, seconds, lid)
        from jigworks.principal import local
        from jigworks.service import audit

        audit.emit(
            "lease.granted",
            actor=principal or local(by),
            subject=audit.Subject("lease", lid),
            lab=self.station_lab(taken.sid),
            station=taken.sid,
            seconds=seconds,
            by=by,
        )
        return {
            "lease_id": lid,
            "station": taken.sid,
            "seconds": seconds,
            "inventory": [str(s) for s in self.inventory.sources],
        }

    def lease_station(self, lease_id: str) -> str | None:
        """The station of an interactive lease, or None."""
        with self._lock:
            return self._interactive.get(lease_id)

    def station_lab(self, station: str) -> str | None:
        """A station's lab (its id may be qualified or not), or None if there's no such station."""
        assert self.inventory is not None
        try:
            return self.inventory.get(station).lab
        except KeyError:
            return None

    def lease_heartbeat(self, lease_id: str) -> bool:
        assert self.index is not None
        return lease_id in self._interactive and self.index.heartbeat(lease_id)

    def lease_end(
        self, lease_id: str, why: str = "ended by the holder", *, principal: Any = None
    ) -> dict[str, Any]:
        from jigworks.sched.operator import give_back

        assert self.stations is not None and self.inventory is not None
        assert self.index is not None
        with self._lock:
            sid = self._interactive.pop(lease_id, None)
        if sid is None:
            raise OperatorError(f"no interactive lease {lease_id}")
        self.index.end_lease(lease_id)
        state = give_back(
            self.stations,
            self.health,
            self.inventory.get(sid),
            reflash=self.config.health.reflash_after_job,
            why=why,
        )
        log.info("lease %s on %s ended (%s): %s", lease_id, sid, why, state)
        from jigworks.service import audit

        audit.emit(
            "lease.released",
            actor=audit.SYSTEM if why.startswith("revoked") else (principal or audit.SYSTEM),
            subject=audit.Subject("lease", lease_id),
            lab=self.station_lab(sid),
            station=sid,
            why=why,
            state=state,
        )
        return {"lease_id": lease_id, "station": sid, "state": state}

    def repro(
        self,
        job_id: str,
        *,
        by: str,
        station: str | None = None,
        any_station: bool = False,
        principal: Any = None,
    ) -> dict[str, Any]:
        """Rebuild a job's commit and rerun it (``jigworks repro``). ``principal``: who asked
        (decision 0016), for the audit log; None or local: the Unix socket's user. Only a
        configured repo's run is reproduced over TCP; over the socket a local directory's run
        is too, without secrets."""
        from jigworks.sched.repro import (
            ReproError,
            find_job,
            job_environments,
            job_seed,
            request_body,
        )
        from jigworks.service.auth import policy

        tree = ResultsTree(self.home.results)
        run, job = find_job(tree, job_id)
        configured = policy.repo_config(self.config, run.repo) is not None
        if not configured and principal is not None and not getattr(principal, "local", False):
            raise ReproError(
                f"run {run.run_id} is of {run.repo or 'no repo'}, not a configured repo: "
                "only the daemon's own user reproduces it (over the Unix socket)"
            )
        body = request_body(
            run,
            job,
            by=by,
            station=station,
            any_station=any_station,
            seed=job_seed(tree, run.run_id, job_id),
            environments=job_environments(tree, run.run_id),
        )
        rid = self.submit(body, principal=principal)
        log.info("repro of %s (run %s) -> run %s", job_id, run.run_id, rid)
        return {"run_id": rid, "original_run": run.run_id, "job_id": job_id}

    # ------------------------------------------------------------------ loops
    def _dispatch_loop(self) -> None:
        assert self.index is not None
        while not self.stop_event.is_set():
            with self._lock:
                self.running = {k: t for k, t in self.running.items() if t.is_alive()}
                free = self.max_runs - len(self.running)
            if free > 0:
                claimed = self.index.claim_next(rank=fairshare.rank(self))
                if claimed is not None:
                    run_id, body = claimed
                    with self._lock:
                        self.logs.setdefault(run_id, EventLog())
                    t = threading.Thread(
                        target=self._run, args=(run_id, body), name=f"run:{run_id}", daemon=True
                    )
                    with self._lock:  # started under the lock: stop() never sees an unstarted one
                        t.start()
                        self.running[run_id] = t
                    continue
            self.stop_event.wait(0.2)

    def _run(self, run_id: str, body: dict[str, Any]) -> None:
        assert self.index is not None
        events = self.logs[run_id]
        checkout: Path | None = None
        mirror: Mirror | None = None
        try:
            if body.get("repo") and not body.get("plan_root"):
                mirror = Mirror(self.home.work / "repos", body["repo"]).fetch(
                    pull_requests=body.get("pr") is not None
                )
                # Resolved once, to a full SHA, before the trust decision: the checkout, the
                # request and the record all use this one, never a name that could move.
                sha = mirror.resolve(body.get("commit") or body.get("ref") or "HEAD")
                body["commit"] = sha
                if (body.get("trust") or "trusted") == "trusted" and not mirror.on_branch_or_tag(
                    sha
                ):
                    # Only a PR head (or unknown): a submit token mustn't make fork code trusted.
                    log.warning("run %s: %s is on no branch or tag: untrusted", run_id, sha[:10])
                    body["trust"] = "untrusted"
                checkout = mirror.checkout(sha, self.home.work / "checkouts" / run_id)
                # the repo's plan where config.yaml says it is (examples/x/jigworks.yaml)
                cfg = next((r for r in self.config.repos if r.url == body["repo"]), None)
                plan_root = checkout / cfg.plan if cfg is not None else checkout
            else:
                plan_root = Path(body["plan_root"])
            req = request_from_json(body, plan_root)
            req.run_id = run_id
            # a restricted token's agents take only runs of its projects (decision 0015); a
            # local directory's run is no configured project's
            run_project = (
                None if body.get("plan_root") else self.config.project_of(body.get("repo"))
            )
            inventory = self.inventory
            if body.get("inventory"):
                inventory = Inventory.load(Path(body["inventory"]))
            engine = Engine(
                self.home,
                self.config,
                inventory,
                index=self.index,
                listener=events.add,
                stations=self.stations if inventory is self.inventory else None,
                health=self.health if inventory is self.inventory else None,
                build_agents=lambda: self.build_agents(run_project),
                grants=self.grants,
                proxy_url=unix_url(self.home.socket),
            )
            engine.publish_http = self.publish_http
            # secrets go to configured repos' runs only, never a local directory's (one cloned
            # by path for a repro, say: decision 0016, section 5.1)
            from jigworks.service.auth.policy import repo_config
            from jigworks.service.secrets import Broker

            configured = repo_config(self.config, body.get("repo")) is not None
            engine.secrets = self.secrets if configured else Broker()
            self.engines[run_id] = engine
            prepared = engine.prepare(req)
            engine.execute(prepared)
        except (RunError, GitError) as e:
            self._fail_run(run_id, body, str(e))
            events.add("error", {"error": str(e)})
            events.add("run_finished", {"run_id": run_id, "outcome": "error"})
        except Exception:
            msg = traceback.format_exc()
            log.error("run %s crashed: %s", run_id, msg)
            self._fail_run(run_id, body, msg)
            events.add("error", {"error": msg})
            events.add("run_finished", {"run_id": run_id, "outcome": "error"})
        finally:
            self.engines.pop(run_id, None)
            self.index.queue_done(run_id)
            if mirror is not None and checkout is not None:
                mirror.remove_checkout(checkout)

    def _fail_run(self, run_id: str, body: dict[str, Any], message: str) -> None:
        tree = ResultsTree(self.home.results)
        try:
            run = tree.read_run(run_id)
        except FileNotFoundError:
            run = RunRecord(run_id=run_id, project="?", event=body.get("event") or "manual")
        run.outcome = "error"
        run.message = message[-2000:]
        run.commit = run.commit or body.get("commit")
        tree.write_run(run)
        assert self.index is not None
        self.index.upsert_run(run)
        if run.project != "?":
            pub = self.publisher()
            pub.finished(run)
            for err in pub.errors:
                log.warning("publish %s: %s", run_id, err)

    def override(self, run_id: str, *, by: str, reason: str, principal: Any = None) -> RunRecord:
        """Record an override and republish the run's statuses and PR comment.
        ``principal``: who asked (decision 0016): checked by ``policy.check_override``, and
        recorded in the audit log and as ``by_id``."""
        from jigworks.principal import local
        from jigworks.records.override import apply_override
        from jigworks.service import audit
        from jigworks.service.auth import policy

        actor = principal if principal is not None else local(by)
        tree = ResultsTree(self.home.results)
        lab_of = self.station_lab if self.inventory is not None else None
        with self._approve_lock:  # one decision at a time: no two overrides of one run
            try:
                run = tree.read_run(run_id)
            except (FileNotFoundError, ValueError):
                run = None  # apply_override says so
            if run is not None:
                try:
                    policy.check_override(
                        actor,
                        run,
                        tree,
                        self.config,
                        lab_of=lab_of,
                    )
                except policy.Forbidden as e:
                    audit.refused(
                        "run.overridden",
                        actor=actor,
                        subject=audit.Subject("run", run.run_id),
                        project=self.config.project_of(run.repo),
                        reason=str(e),
                        labs=policy.override_labs(run, tree, lab_of),
                    )
                    raise
            run = apply_override(
                tree,
                self.index,
                run_id,
                by=by,
                reason=reason,
                principal=principal,
                project_of=self.config.project_of,
                lab_of=lab_of,
            )
        log.info("run %s overridden by %s: %s", run_id, by, reason)
        pub = self.publisher()
        pub.finished(run)
        for err in pub.errors:
            log.warning("publish %s: %s", run_id, err)
        return run

    def publisher(self) -> Any:
        from jigworks.integrations.publish import Publisher

        return Publisher(self.home, self.config, self.publish_http)

    # ------------------------------------------------------------------ trust (D17)
    def approve(
        self,
        commit: str,
        *,
        by: str,
        via: str = "cli",
        may: Callable[[str], bool] | None = None,
        principal: Any = None,
        repo: str | None = None,
        author_id: int | str | None = None,
    ) -> dict[str, Any]:
        """Approve an untrusted commit: re-run it as ``approved`` (hardware jobs included).
        ``may``: whether the caller may act for a repo URL (its token's projects).
        ``principal``: who asked (decision 0016): checked by ``policy.check_approve``, and
        recorded in the audit log and as ``by_id``. Without one, a ``PR comment`` approval is
        the comment's forge author (``author_id``: its immutable forge id); anything else is the
        Unix socket's user. ``repo``: approve the commit's runs of this repo only; without it,
        a commit waiting in more than one repo is refused."""
        from jigworks.integrations.trust import ApprovalStore
        from jigworks.integrations.webhooks import norm_url
        from jigworks.principal import local
        from jigworks.service import audit
        from jigworks.service.auth import policy

        actor: Any = principal if principal is not None else local(by)

        assert self.index is not None
        commit = commit.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{7,40}", commit):
            raise ApprovalError("give a commit SHA (at least 7 hex digits)")
        with self._approve_lock:
            rows = self.index.awaiting_approval(commit)
            if repo is not None:  # a PR comment approves its own repo's runs, nobody else's
                rows = [r for r in rows if r["repo"] and norm_url(r["repo"]) == norm_url(repo)]
            if not rows:
                raise ApprovalError(
                    f"no run is waiting for approval of commit {commit}"
                    + (f" in {repo}" if repo is not None else "")
                )
            if len({r["commit"] for r in rows}) > 1:
                raise ApprovalError(f"{commit} matches several commits; give more digits")
            repos = sorted({norm_url(r["repo"]) for r in rows if r["repo"]})
            if len(repos) > 1:
                raise ApprovalError(
                    f"{commit} waits for approval in several repos ({', '.join(repos)}): "
                    "name the one to approve (--repo)"
                )
            tree = ResultsTree(self.home.results)
            run = tree.read_run(rows[0]["id"])
            assert run.commit is not None and run.repo is not None
            project = self.config.project_of(run.repo)
            if principal is None and via.startswith("PR comment"):  # the comment's author
                actor = _forge_actor(policy.forge_kind(self.config, run.repo), by, author_id)
            known_labs = [s.lab for s in self.inventory.stations] if self.inventory else ()
            # where approved code would run: their lab-admins read the event (decision 0016)
            labs = policy.approve_labs(self.config, project, known_labs)
            refusal: str | None = None
            if may is not None and not may(run.repo):
                refusal = (
                    f"{run.commit[:10]} is a commit of {project!r}, "
                    "a project this token doesn't act for"
                )
            else:
                try:
                    policy.check_approve(actor, run, self.config, known_labs=known_labs)
                except policy.Forbidden as e:
                    refusal = str(e)
            if refusal is not None:
                audit.refused(
                    "run.approved",
                    actor=actor,
                    subject=audit.Subject("run", run.run_id),
                    project=project,
                    reason=refusal,
                    labs=labs,
                )
                raise ApprovalForbidden(refusal)
            store = ApprovalStore(self.home.approvals)
            done = store.get(run.repo, run.commit)
            if done is not None:
                raise ApprovalError(
                    f"{run.commit[:10]} was already approved by {done['by']} ({done['at']})"
                )
            # required: if it can't be recorded, the approval isn't made (decision 0016)
            audit.emit(
                "run.approved",
                actor=actor,
                subject=audit.Subject("run", run.run_id),
                labs=labs,
                project=project,
                commit=run.commit,
                repo=run.repo,
                via=via,
                approved_runs=[r["id"] for r in rows],
            )
            entry = store.add(run.repo, run.commit, by=by, via=via, pr=run.pr, by_id=actor.id)
            rid = self.submit(
                {
                    "repo": run.repo,
                    "ref": run.ref,
                    "commit": run.commit,
                    "event": run.event,
                    "trigger": "approval",
                    "priority": "pr",
                    "trust": "approved",
                    "pr": run.pr,
                    "author": run.author,
                    "approval": {"by": by, "by_id": actor.id, "at": entry["at"]},
                    "baseline_run": run.baseline_run,
                    "project": run.project,
                }
            )
            for row in rows:  # the runs that waited now point at the approved one
                waited = tree.read_run(row["id"])
                waited.message = f"approved by {by}: continued in run {rid}"
                tree.write_run(waited)
        log.info("commit %s approved by %s (%s) -> run %s", run.commit[:10], by, via, rid)
        return {"run_id": rid, "commit": run.commit, "approved_runs": [r["id"] for r in rows]}

    def _pr_body(self, repo: Any, t: Any) -> dict[str, Any] | None:
        """Trust and baseline for a PR head the poller found; None: don't run it."""
        from jigworks.integrations.forge import ForgeError, forge_for
        from jigworks.integrations.trust import ApprovalStore, decide_pr

        assert self.index is not None
        forge = None
        if repo.forge is not None:
            try:
                forge = forge_for(repo, self.publish_http)
            except ForgeError as e:
                log.warning("%s: %s", repo.url, e)
        d = decide_pr(forge, t.pr, t.sha, t.base_branches)
        if not d.run:
            log.info("PR %s@%s not run: %s", t.pr, t.sha[:10], d.why)
            return None
        body: dict[str, Any] = {"trust": d.trust, "pr": t.pr, "author": d.author}
        if d.base_ref:  # what a trusted PR's secrets' refs match (decision 0016, 5.1)
            body["base_ref"] = d.base_ref
        if d.trust == "untrusted":
            approved = ApprovalStore(self.home.approvals).get(repo.url, t.sha)
            if approved is not None:
                body["trust"] = "approved"
                body["approval"] = {"by": approved["by"], "at": approved["at"]}
        if d.base_ref and t.project:
            rows = self.index.find_runs(project=t.project, ref=d.base_ref)
            if rows:
                body["baseline_run"] = rows[0]["id"]
        log.info("PR %s@%s: %s (%s)", t.pr, t.sha[:10], body["trust"], d.why)
        return body

    def _scan_approvals(self, repo: Any) -> None:
        """``/jigworks approve <sha>`` comments by maintainers on PRs that wait for approval."""
        from jigworks.integrations.forge import PullRequest, forge_for
        from jigworks.integrations.trust import ApprovalStore, approver
        from jigworks.integrations.webhooks import norm_url

        assert self.index is not None
        rows = [
            r
            for r in self.index.awaiting_approval()
            if r["repo"] and norm_url(r["repo"]) == norm_url(repo.url)
        ]
        if not rows:
            return
        forge = forge_for(repo, self.publish_http)
        if forge is None:
            return
        store = ApprovalStore(self.home.approvals)
        tree = ResultsTree(self.home.results)
        checked: set[str] = set()
        for row in rows:
            run = tree.read_run(row["id"])
            if run.pr is None or not run.commit or run.commit in checked:
                continue
            checked.add(run.commit)
            if store.get(repo.url, run.commit) is not None:
                continue
            c = approver(
                forge,
                forge.comments(PullRequest(run.pr)),
                run.commit,
                author=run.author,  # never the PR's own author (decision 0016, section 4.3)
                maintainers_approve="maintainer" in repo.policy.approve,
            )
            if c is not None:
                try:
                    self.approve(
                        run.commit,
                        by=c.author,
                        via=f"PR comment {c.id}",
                        repo=repo.url,  # this repo's runs only: the comment's on its PR
                        author_id=c.author_id,
                    )
                except ApprovalError as e:
                    log.info("approval comment %s: %s", c.id, e)

    def _lease_sweeper(self) -> None:
        assert self.index is not None
        while not self.stop_event.wait(self.lease_sweep_s):
            for lid in self.index.revoke_stale_leases():
                log.warning("lease %s revoked: no heartbeat or out of time", lid)
                if lid not in self._interactive:  # a job's: the interactive ones in lease_end
                    from jigworks.service import audit

                    audit.emit(
                        "lease.released",
                        actor=audit.SYSTEM,
                        subject=audit.Subject("lease", lid),
                        why="revoked: no heartbeat or out of time",
                    )
                if lid in self._interactive:
                    try:
                        self.lease_end(lid, "revoked: no heartbeat or out of time")
                    except Exception:
                        log.error("ending lease %s: %s", lid, traceback.format_exc())

    def _schedule_loop(self) -> None:
        """Start runs for plan events with ``cron`` (triggers/schedule.py)."""
        from datetime import datetime

        from jigworks.git.schedule import due
        from jigworks.plan.models import Plan
        from jigworks.util.yamlio import load_yaml

        since = datetime.now().astimezone()
        while not self.stop_event.wait(self.schedule_tick_s):
            if not self.poll_enabled:
                continue
            now = datetime.now().astimezone()
            for repo in self.config.repos:
                try:
                    mirror = Mirror(self.home.work / "repos", repo.url)
                    if not mirror.path.exists():
                        mirror.fetch()
                    default = mirror.default_branch() or "main"
                    text = mirror.show(f"refs/heads/{default}", repo.plan)
                    if text is None:
                        continue
                    plan = Plan.model_validate(load_yaml(text, name=repo.plan).data)
                    for d in due(plan, since, now):
                        rid = self.submit(
                            {
                                "repo": repo.url,
                                "ref": d.branch or default,
                                "event": d.event,
                                "trigger": "schedule",
                                "priority": "nightly",
                            }
                        )
                        log.info("scheduled %s on %s -> run %s", d.event, repo.url, rid)
                except Exception:
                    log.error("schedule %s: %s", repo.url, traceback.format_exc())
            since = now

    def _poll_loop(self) -> None:
        from jigworks.git.poller import poll_repo

        assert self.index is not None
        next_poll = self._next_poll
        while not self.stop_event.wait(1):
            if not self.poll_enabled:
                continue
            for repo in self.config.repos:
                now = time.monotonic()
                if now < next_poll.get(repo.url, 0):
                    continue
                next_poll[repo.url] = now + parse_duration(repo.poll_interval)
                seen = self.index.poll_seen(repo.url)
                idx = self.index
                try:
                    triggers = poll_repo(
                        repo,
                        self.home.work / "repos",
                        seen,
                        lambda ref, sha, u=repo.url, i=idx: i.poll_set(u, ref, sha),
                        first_poll=not seen,
                    )
                except Exception:
                    log.error("poll %s crashed: %s", repo.url, traceback.format_exc())
                    continue
                for t in triggers:
                    body: dict[str, Any] = {
                        "repo": t.repo,
                        "ref": t.ref,
                        "commit": t.sha,
                        "event": t.event,
                        "trigger": "poller",
                        "priority": t.priority,
                        "project": t.project,
                    }
                    if t.pr is not None:
                        extra = self._pr_body(repo, t)
                        if extra is None:
                            continue
                        body.update(extra)
                    rid = self.submit(body)
                    log.info("%s %s@%s -> run %s (%s)", t.event, t.ref, t.sha[:10], rid, t.priority)
                if repo.pull_requests and repo.forge is not None:
                    try:
                        self._scan_approvals(repo)
                    except Exception:
                        log.error("approvals %s: %s", repo.url, traceback.format_exc())

    # ------------------------------------------------------------------ HTTP API
    def _start_server(self) -> None:
        """The API on the Unix socket (the CLI's), plus TCP if ``api.listen`` is set."""
        import socket as socketlib

        import uvicorn

        from jigworks.api.app import create_app

        path = self.home.socket
        path.unlink(missing_ok=True)
        # Bound here, not by uvicorn, which would make the socket world-writable.
        uds = socketlib.socket(socketlib.AF_UNIX, socketlib.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            uds.bind(str(path))
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        servers: list[tuple[uvicorn.Server, list[socketlib.socket] | None]] = [
            (self._uvicorn(create_app(self, tcp=False)), [uds])
        ]
        if self.config.api.listen:
            host, _, port = self.config.api.listen.rpartition(":")
            servers.append(
                (
                    self._uvicorn(
                        create_app(self, tcp=True), host=host or "127.0.0.1", port=int(port)
                    ),
                    None,
                )
            )
        for server, socks in servers:
            t = threading.Thread(
                target=server.run, kwargs={"sockets": socks}, name="api", daemon=True
            )
            t.start()
            self._threads.append(t)
            deadline = time.monotonic() + 10
            while not server.started and t.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            if not server.started:
                raise RuntimeError("the API server didn't start (port in use?)")
        self._servers = [s for s, _ in servers]

    @staticmethod
    def _uvicorn(app: Any, **kw: Any) -> Any:
        import uvicorn

        from jigworks.remote.tunnel import PING_S, PING_TIMEOUT_S

        cfg = uvicorn.Config(
            app,
            log_level="warning",
            lifespan="off",
            access_log=False,
            ws_ping_interval=PING_S,  # agents' tunnels (D39): a stalled one closes soon
            ws_ping_timeout=PING_TIMEOUT_S,
            **kw,
        )
        return uvicorn.Server(cfg)

    def poll_now(self, repo_url: str) -> None:
        """Poll this repo at the next poller tick (a verified webhook)."""
        self._next_poll[repo_url] = 0.0
