"""``hillab daemon``: the queue, scheduler, workers, poller and a local API on a Unix socket.

The daemon is the only writer to the index while it runs (it holds ``writer.lock``); a
``hillab run`` while it's up submits to it instead of driving hardware itself.
"""

from __future__ import annotations

import functools
import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from hillab import health as liveness
from hillab import plugins
from hillab import store as store_hooks
from hillab.home import Config, Home
from hillab.policy import UNSET
from hillab.records.index import Index
from hillab.records.models import RunRecord
from hillab.records.writer import ResultsTree
from hillab.remote.registry import AgentState
from hillab.sched import agents, approvals, leasing, loops
from hillab.sched.engine import PRIORITY_VALUE, Engine
from hillab.sched.equipment import status as equipment_status
from hillab.sched.health import HealthKeeper
from hillab.sched.load import WorkerLoad
from hillab.sched.operator import OperatorError, forgotten_lab
from hillab.sched.projects import row_project
from hillab.sched.runstate import EventLog
from hillab.sched.state import SchedState
from hillab.sched.stations import StationBook
from hillab.sched.writer_lock import (
    WriterLock,
)
from hillab.station.inventory import Inventory
from hillab.util.ids import new_id
from hillab.util.timefmt import parse_duration

log = logging.getLogger("hillab.daemon")


class Daemon:
    def __init__(
        self,
        home: Home,
        config: Config,
        inventory: Inventory | None,
        *,
        max_runs: int | None = None,
        poll: bool = True,
    ):
        self.home = home.ensure()
        self.config = config
        self.inventory = inventory
        self.max_runs = config.max_runs if max_runs is None else max_runs
        self.poll_enabled = poll
        self.index: Index | None = None
        self._state: SchedState | None = None
        self.writer = WriterLock(home, connect_wait=parse_duration(config.store.connect_wait))
        self.stop_event = threading.Event()
        self.logs: dict[str, EventLog] = {}
        self.running: dict[str, threading.Thread] = {}
        self.cancelled: dict[str, str] = {}  # run id -> who cancelled it, before its engine began
        # jobs broken by an agent's link, by agent: when (decision 0024, section 4). They count
        # against the agent, shown beside its link health, never against its stations.
        self.link_faults: dict[str, list[float]] = {}
        self.engines: dict[str, Engine] = {}
        self.stations: StationBook | None = None
        self.health: HealthKeeper | None = None
        self.equipment: Any = None  # sched/equipment.py's EquipmentBook (decision 0039)
        self._lock = threading.Lock()
        self._servers: list[Any] = []
        self._next_poll: dict[str, float] = {}
        self.schedule_tick_s = 20.0
        self.publish_http: Any = None  # tests replay recorded forge/chat responses here
        self.store_mirror: Any = None  # the mirror plug-in's, made at start
        self._approve_lock = threading.Lock()
        self.load = WorkerLoad()  # the workers', over every run
        self.finish_lock = threading.Lock()  # the engines': a run's end, file and index
        self._import_lock = threading.Lock()  # one import at a time: runs shared by a key
        self.imports_tick_s = 60.0
        self._interactive: dict[str, str] = {}  # interactive lease id -> station
        from hillab.remote.grants import Grants

        # each interactive lease's grant on the station proxy (decision 0022): its holder drives
        # the station from any machine, through /leases/{lease}/stations/{station}
        self.lease_grants = Grants("lease", config.limits.upload_gb)
        self.lease_sweep_s = 5.0
        self._threads: list[threading.Thread] = []
        # Remote agents (M5): their stations live in <home>/agents/*.yaml inventory files.
        if self.inventory is None:
            self.inventory = Inventory()
        self.agents: dict[str, AgentState] = {}
        self._agent_owners: dict[str, dict[str, Any]] = {}  # agent name -> its token's id, lists
        self._tunnel_openers: dict[str, str] = {}  # agent name -> the token that opened it
        from hillab.remote.tunnel import TunnelHub

        self.tunnels = TunnelHub()  # agents that dial out (D39)
        # attempts' tokens for the station proxy (decision 0015): the workers plug-in's
        self.grants: Any = None
        # people's sessions and secrets for trusted runs (decision 0016)
        from hillab.secrets import Broker

        self.sessions: Any = None  # people's logins: the auth plug-in's (daemon_init)
        self.secrets: Broker = plugins.secrets_broker(config, self.home)
        self.agents_dir = self.home.root / "agents"
        agents.load_files(self)
        plugins.daemon_init(self)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self.writer.acquire("daemon")
        self.writer.watch(self.stop_event)  # PostgreSQL: the lock lost stops the daemon
        from hillab.api.tokens import token_warnings

        for w in token_warnings(self.config, self.home.tokens):
            log.warning("tokens: %s", w)
        from hillab import audit

        self._audit_sink = plugins.audit_sink(self.home, self.config)
        audit.install(self._audit_sink)
        self.index = Index(
            self.home.index_location,
            pool_size=self.config.store.pool_size,
            max_overflow=self.config.store.max_overflow,
        )
        # the writer's advisory lock, the store id, lost runs (stream S)
        store_hooks.on_start(self)
        plugins.on_start(self)  # audit: its chain checked, audit.started; the mirror made
        from hillab.secrets.leftovers import recover

        recover(
            self.home, self.secrets.source()
        )  # before anything serves or reruns them (0016, 5.3)
        plugins.on_ready(self)  # the mirror: only once leftovers are redacted
        n = self.state.requeue_running()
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
            persist=self.state.save_station,
            record_event=self.state.station_event,
            initial=self.state.station_states(),
        )
        self.stations.reachable = self.agent_reachable
        self.stations.agent_of = lambda sid: agents.agent_of(self, sid)
        self.stations.free_elsewhere = self.agent_free
        from hillab.build import retention
        from hillab.sched import equipment

        self.equipment = equipment.start(self)
        for sid in self.stations.settle():
            log.warning("station %s was in use when the last daemon stopped: suspect", sid)
        plugins.stations_ready(self)  # fair share: its ledger, seeded from the index
        self.health = HealthKeeper(
            self.stations,
            self.inventory,
            self.home,
            self.config.health,
            on_station=lambda sid, state, detail: self.publisher().station(sid, state, detail),
            reachable=self.agent_reachable,
            board_missing=lambda sid: agents.board_missing(self, sid),
        ).start()
        self._start_server()
        for target, name in (
            (functools.partial(loops.dispatch_loop, self), "dispatch"),
            (functools.partial(leasing.sweeper, self), "leases"),
            (functools.partial(leasing.keeper, self), "lease-keeper"),
            (functools.partial(loops.poll_loop, self), "poller"),
            (functools.partial(loops.schedule_loop, self), "schedule"),
            (functools.partial(agents.watch, self), "agents"),
            (functools.partial(loops.imports_loop, self), "imports"),
            (
                functools.partial(
                    retention.loop, self.home, self.config.artifacts, self.stop_event
                ),
                "artifacts",
            ),
        ):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        liveness.ready(self)  # READY=1; /readyz may say ready

    def stop(self) -> None:
        liveness.stopping(self)  # STOPPING=1; health checks fail
        self.stop_event.set()
        with self._lock:  # a run not among them yet sees stop_event when it would join them
            engines = list(self.engines.values())
            threads = list(self.running.values())
        for eng in engines:
            eng.cancel()
        for t in threads:
            if t.ident is not None:  # started
                t.join(timeout=60)
        if self.health is not None:
            self.health.stop()
        plugins.on_stop(self)  # the mirror stopped, among others
        for server in self._servers:
            server.should_exit = True
        self.home.socket.unlink(missing_ok=True)
        if getattr(self, "_audit_sink", None) is not None:
            from hillab import audit

            audit.uninstall(self._audit_sink)
        self.writer.release()

    @property
    def state(self) -> SchedState:
        """The queue, leases and station state, on the index's database (``sched/state.py``)."""
        if self.index is None:
            raise RuntimeError("the daemon hasn't opened its index")
        if self._state is None or self._state.index is not self.index:
            self._state = SchedState(self.index)
        return self._state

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
                ci_url=body.get("ci_url"),
            )
        )
        self.state.enqueue(
            run_id,
            PRIORITY_VALUE.get(priority, 50),
            body,
            project=self.config.project_of(body.get("repo")),
        )
        if principal is not None or body.get("trigger") not in ("poller", "schedule", "approval"):
            from hillab import audit
            from hillab.principal import local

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

    def import_results(self, req: Any, *, principal: Any = None) -> Any:
        """``hillab import junit``: a CI job's results into an imported run
        (``records/importer.py``), one import at a time. ``principal``: who asked, for the
        audit log (a new run's ``run.submitted``)."""
        from hillab.records.importer import apply_import

        assert self.index is not None
        with self._import_lock:
            res = apply_import(
                ResultsTree(self.home.results),
                self.index,
                req,
                requested_by=getattr(principal, "name", None),
            )
        if res.created:
            from hillab import audit
            from hillab.principal import local

            audit.emit(
                "run.submitted",
                actor=principal or local(),
                subject=audit.Subject("run", res.run.run_id),
                project=self.config.project_of(res.run.repo),
                repo=res.run.repo,
                ref=res.run.ref,
                commit=res.run.commit,
                event=res.run.event,
                trigger="import",
            )
        if res.closed:
            loops.imported_closed(self)
        return res

    def close_idle_imports(self) -> list[str]:
        """Close the imported runs idle for ``imports.close_after``; their ids."""
        from hillab.records.importer import close_idle
        from hillab.util.timefmt import parse_duration

        after = self.config.imports.close_after
        if after is None or self.index is None:
            return []
        with self._import_lock:
            closed = close_idle(ResultsTree(self.home.results), self.index, parse_duration(after))
        if closed:
            log.info("closed idle imported runs: %s", ", ".join(closed))
            loops.imported_closed(self)
        return closed

    def claim_tunnel(self, name: str, token_id: str) -> str | None:
        """See ``agents.claim_tunnel``."""
        return agents.claim_tunnel(self, name, token_id)

    def tunnel_without_token(self, name: str) -> None:
        """Agent ``name``'s tunnel is opened over the Unix socket: no token's end closes it."""
        with self._lock:
            self._tunnel_openers.pop(name, None)

    def adopt_agent(self, name: str, token_ref: str, actor: Any = None) -> dict[str, Any]:
        """See ``agents.adopt``."""
        return agents.adopt(self, name, token_ref, actor)

    def disown_agent(self, name: str, actor: Any = None) -> dict[str, Any]:
        """See ``agents.disown``."""
        return agents.disown(self, name, actor)

    def register_agent(self, body: dict[str, Any], principal: Any = None) -> dict[str, Any]:
        """See ``agents.register``."""
        return agents.register(self, body, principal)

    def connected_workers(self, project: Any = UNSET) -> list[Any]:
        """See ``agents.connected_workers``."""
        return agents.connected_workers(self, project)

    def agent_free(self, sid: str) -> bool:
        """See ``agents.free``."""
        return agents.free(self, sid)

    def agent_reachable(self, sid: str) -> bool:
        return agents.reachable(self, sid)

    def status(self) -> dict[str, Any]:
        assert self.index is not None and self.stations is not None
        queue = self.state.queue()
        for q in queue:
            q["project"] = row_project(self.config, q)
        from hillab import __version__

        return {
            "version": __version__,  # the coordinator's build, for bug reports
            "queue": queue,
            "running": sorted(self.running),
            "stations": {
                sid: {
                    "state": i.state,
                    "health": round(i.health, 3),
                    "owner": i.owner,
                    # asked to drain, and waiting for its job or lease to end: by whom, and why
                    **({"drain_pending": i.drain_pending} if i.drain_pending is not None else {}),
                    **({"drains": list(i.drains)} if i.drains else {}),  # every request in force
                    # behind quarantined or drained equipment: no jobs, whatever its state
                    **({"held": why} if (why := self.stations.held(sid)) is not None else {}),
                }
                for sid, i in self.stations.info.items()
            },
            "leases": self.state.active_leases(),
            "agents": {n: self.agent_json(n, a) for n, a in sorted(self.agents.items())},
            "held": {
                sid: why
                for sid in self.stations.info
                if (why := self.stations.held(sid)) is not None
            },
            "equipment": [
                {
                    k: p.get(k)
                    for k in (
                        *("id", "name", "behind", "state", "detail", "since", "stations"),
                        *("check", "check_ok"),
                    )
                }
                for p in equipment_status(self)
            ],
            **plugins.status(self),  # audit; fair share's "share"
        }

    def agent_json(self, name: str, agent: Any) -> dict[str, Any]:
        """A registration with its link quality (decision 0022): measured on a tunnel only; and
        how many jobs its link broke in the last day (decision 0024)."""
        stats = self.tunnels.link(name)
        return {
            **agent.to_json(),
            "quality": stats.to_json() if stats else {"measured": False},
            "link_faults": self.recent_link_faults(name),
        }

    LINK_FAULT_WINDOW_S = 86400.0

    def note_link_fault(self, agent: str) -> None:
        with self._lock:
            cut = time.time() - self.LINK_FAULT_WINDOW_S
            seen = [t for t in self.link_faults.get(agent, []) if t > cut]
            self.link_faults[agent] = [*seen, time.time()]

    def recent_link_faults(self, agent: str) -> int:
        cut = time.time() - self.LINK_FAULT_WINDOW_S
        return sum(1 for t in self.link_faults.get(agent, []) if t > cut)

    def requalify(
        self,
        station: str,
        *,
        cycles: int | None = None,
        drained_for: str | None = None,
        principal: Any = None,
    ) -> dict[str, Any]:
        """``drained_for``: end only the drains asked for with this reason."""
        assert self.stations is not None and self.health is not None and self.inventory is not None
        sid = self.inventory.get(station).qualified_id
        held = self.stations.held(sid)
        if held is not None:
            return {
                "ok": False,
                # held reads "behind <piece>, <state>"; users say "on hold" ("held" is lease reuse)
                "message": f"{sid} is on hold {held}: requalify it with "
                f"`hillab lab requalify {held.removeprefix('behind ').split(', ')[0]}`",
            }
        if not self.stations.acquire(
            sid,
            "requalify",
            allow_states={"ready", "suspect", "quarantined", "drained", "leased"},
            lease=False,
        ):
            return {"ok": False, "message": f"{sid} is busy"}
        try:
            res = self.health.requalify(sid, cycles, drained_for)
        finally:
            self.stations.release(sid)
        from hillab import audit
        from hillab.principal import local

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
            **({"kept": res.kept} if res.kept else {}),  # others' drains: why it stays drained
        }

    # ------------------------------------------------------------------ operator commands
    def drain(
        self, station: str, *, by: str, reason: str = "", principal: Any = None
    ) -> dict[str, Any]:
        from hillab import audit
        from hillab.principal import local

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
        from hillab import audit
        from hillab.principal import local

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

    def forget_station(self, station: str, *, by: str, principal: Any = None) -> dict[str, Any]:
        """Forget a station no agent or station file offers any more: its state row goes, so
        the report stops listing it; its events and results stay. KeyError: no such station.
        OperatorError: it's still in the inventory."""
        from hillab import audit
        from hillab.principal import local

        assert self.inventory is not None
        sid = station.replace("~", "/")
        try:
            live = self.inventory.get(sid).qualified_id
        except KeyError:
            live = None
        if live is not None:
            raise OperatorError(
                f"{live} is in the inventory; take it out of its station file (or stop its "
                "agent) first"
            )
        if sid not in self.state.station_states():
            raise KeyError(sid)
        audit.emit(  # required, before the change
            "station.forgotten",
            actor=principal or local(by),
            subject=audit.Subject("station", sid),
            lab=forgotten_lab(sid),
            by=by,
        )
        self.state.forget_station(sid)
        return {"station": sid, "forgotten": True}

    def lease_start(
        self,
        selector: str,
        *,
        by: str,
        seconds: float,
        via_proxy: bool = False,
        labs: list[str] | None = None,
        principal: Any = None,
    ) -> dict[str, Any]:
        """See ``leasing.start``."""
        return leasing.start(
            self,
            selector,
            by=by,
            seconds=seconds,
            via_proxy=via_proxy,
            labs=labs,
            principal=principal,
        )

    def lease_station(self, lease_id: str) -> str | None:
        """See ``leasing.leased_station``."""
        return leasing.leased_station(self, lease_id)

    def station_lab(self, station: str) -> str | None:
        """See ``leasing.station_lab``."""
        return leasing.station_lab(self, station)

    def lease_heartbeat(self, lease_id: str) -> bool:
        return leasing.heartbeat(self, lease_id)

    def lease_end(
        self, lease_id: str, why: str = "ended by the holder", *, principal: Any = None
    ) -> dict[str, Any]:
        return leasing.end(self, lease_id, why, principal=principal)

    def repro(
        self,
        job_id: str,
        *,
        by: str,
        station: str | None = None,
        any_station: bool = False,
        principal: Any = None,
    ) -> dict[str, Any]:
        """Rebuild a job's commit and rerun it (``hillab repro``). ``principal``: who asked
        (decision 0016), for the audit log; None or local: the Unix socket's user. Only a
        configured repo's run is reproduced over TCP; over the socket a local directory's run
        is too, without secrets."""
        from hillab import policy
        from hillab.sched.repro import (
            ReproError,
            find_job,
            job_environments,
            job_seed,
            request_body,
        )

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

    def cancel_run(
        self, run_id: str, *, by: str, principal: Any = None, why: str | None = None
    ) -> str:
        """Cancel a queued, running or held run (decision 0023): ``"dequeued"`` (it never
        started, or waited for an approval; its record ends ``incomplete``), ``"stopping"`` (its engine stops its jobs) or
        ``"finished"`` (nothing to do). ``why``: what a held run's message says instead of
        ``by``. KeyError: no such run."""
        from hillab import audit
        from hillab.principal import local
        from hillab.util.timefmt import iso

        tree = ResultsTree(self.home.results)
        with self.finish_lock:  # not between an ending run's file and its index row
            try:
                run = tree.read_run(run_id)
            except FileNotFoundError:
                raise KeyError(run_id) from None
            if run.outcome not in ("queued", "running", "awaiting_approval"):
                return "finished"  # its record is final (its thread may still be tidying up)
            audit.emit(  # required: no record of it, no cancel
                "run.cancelled",
                actor=principal or local(),
                subject=audit.Subject("run", run_id),
                project=self.config.project_of(run.repo),
                by=by,
            )
            held = run.outcome == "awaiting_approval"
            if self.state.queue_cancel(run_id) or held:
                # a run held for approval is in no queue and has no engine: nothing else ends it,
                # and an approval later must not continue it
                run.outcome = "incomplete"
                run.message = (
                    f"cancelled: {why}"
                    if held and why
                    else f"cancelled by {by} while awaiting approval"
                    if held
                    else f"cancelled by {by} before it started"
                )
                run.finished_at = iso()
                tree.write_run(run)
                assert self.index is not None
                self.index.upsert_run(run)
                log = self.logs.get(run_id)
                if log is not None:
                    log.add("run_finished", {"run_id": run_id, "outcome": run.outcome})
                return "dequeued"
        with self._lock:
            self.cancelled[run_id] = by  # claimed, its engine not made yet: run_one sees it
            eng = self.engines.get(run_id)
        if eng is not None:
            eng.cancel(by=by)
        return "stopping"

    def override(self, run_id: str, *, by: str, reason: str, principal: Any = None) -> RunRecord:
        """Record an override and republish the run's statuses and PR comment.
        ``principal``: who asked (decision 0016): checked by ``policy.check_override``, and
        recorded in the audit log and as ``by_id``."""
        from hillab import audit, policy
        from hillab.principal import local
        from hillab.records.override import apply_override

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
        return plugins.publisher(self.home, self.config, self.publish_http)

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
        """See ``approvals.approve``."""
        return approvals.approve(
            self,
            commit,
            by=by,
            via=via,
            may=may,
            principal=principal,
            repo=repo,
            author_id=author_id,
        )

    # ------------------------------------------------------------------ HTTP API
    def _start_server(self) -> None:
        """The API on the Unix socket (the CLI's), plus TCP if ``api.listen`` is set."""
        import socket as socketlib

        import uvicorn

        from hillab.api.app import create_app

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

        from hillab.remote.tunnel import PING_S, PING_TIMEOUT_S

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
