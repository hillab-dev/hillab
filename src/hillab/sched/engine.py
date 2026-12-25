"""The run lifecycle, shared by ``hillab run`` (in-process) and the daemon.

1. Resolve: load and check the plan, pin the commit, record provenance, check the toolchain.
2. Compile: plan + event -> job graph.
3. Build, 4. Run: dispatch every job whose inputs are ready, as slots and stations allow.
5. Diagnose and retry: ``broken`` + station diagnosis -> another station; ``failed`` -> ``retries``.
6. Gate, 7. Report (hooks; see ``records/``).

The run loop is here; the rest is in modules of functions that take the engine (decision 0020,
section 6): ``environments`` (decision 0010), ``picking`` (stations for an attempt), ``builds``,
``job_attempts``, ``attempt_secrets`` (decision 0016), ``holds`` (lease reuse, D33).
``runstate`` holds the request, the prepared run and each job's state.
"""

from __future__ import annotations

import os
import threading
import time
import traceback
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from hillab import placement
from hillab.build import provenance as prov
from hillab.build.artifacts import ArtifactBlobs
from hillab.build.environments import Resolution
from hillab.build.runner import BuildContext
from hillab.home import Config, Home
from hillab.plan.check import check_plan
from hillab.plan.compile import (
    CompileError,
    compile_plan,
)
from hillab.plan.loader import load_plan
from hillab.plan.models import NODE_RUNNERS, Build, Plan
from hillab.records.models import (
    DiagnosisRecord,
    JobSummary,
    Provenance,
    RunRecord,
    TestRecord,
)
from hillab.records.writer import ResultsTree
from hillab.sched import attempt_secrets, builds, environments, holds, job_attempts, picking
from hillab.sched.health import HealthKeeper
from hillab.sched.load import WorkerLoad
from hillab.sched.runstate import (
    PRIORITY_VALUE,
    JobState,
    Listener,
    PreparedRun,
    Priority,
    RunError,
    RunRequest,
    partial_filters,
)
from hillab.sched.state import SchedState
from hillab.sched.stations import StationBook
from hillab.station.inventory import Inventory, apply_lab_labels
from hillab.station.providers import registry as providers
from hillab.util.env import run_env
from hillab.util.ids import new_id
from hillab.util.timefmt import iso, utcnow

# imported from here by the rest of HIL Lab (they moved to runstate.py)
__all__ = [
    "PRIORITY_VALUE",
    "Engine",
    "JobState",
    "PreparedRun",
    "Priority",
    "RunError",
    "RunRequest",
]


class Engine:
    def __init__(
        self,
        home: Home,
        config: Config | None = None,
        inventory: Inventory | None = None,
        *,
        index: Any = None,
        listener: Listener | None = None,
        stations: StationBook | None = None,
        health: HealthKeeper | None = None,
        connected_workers: Callable[[], list[Any]] | None = None,
        grants: Any = None,
        links: Any = None,
        proxy_url: str | None = None,
        link_fault: Callable[[str], None] | None = None,
        load: WorkerLoad | None = None,
    ):
        # The station proxy (decision 0015): with a daemon, attempts reach agents' stations
        # through it with an attempt token (remote/grants.py), never with an agent's key.
        self.grants = grants
        # an agent's link quality by name (remote/link.LinkStats, or None: not measured)
        self.links = links
        # a job its agent's link broke: told to the daemon, which counts it against the agent
        self.link_fault = link_fault
        self.proxy_url = proxy_url
        # the workers connected now (remote/workerclient.WorkerClient; the daemon's)
        self.connected_workers = connected_workers or (lambda: [])
        self.load = load or WorkerLoad()  # how busy they are (the daemon's: every run's jobs)
        self._sources: dict[str, tuple[bytes, str]] = {}  # run id -> its packed plan dir
        self.home = home.ensure()
        self.config = config or Config()
        self.inventory = inventory
        self.index = index
        self.state = SchedState(index) if index is not None else None
        self.results = ResultsTree(home.results)
        self.store = ArtifactBlobs(home.artifacts)
        self.listener = listener or (lambda kind, data: None)
        # a sandboxed worker's: () -> Builder.sandboxed, the egress sandbox an untrusted run
        # prepares its environments in (decision 0015); None: untrusted runs prepare none
        self.env_sandbox: Callable[[], Any] | None = None
        h = self.config.health
        self.stations = stations or StationBook(
            inventory,
            home.locks,
            self.results,
            ewma_alpha=h.ewma_alpha,
            quarantine_threshold=h.quarantine_threshold,
            quarantine_min_jobs=h.quarantine_min_jobs,
            persist=getattr(self.state, "save_station", None),
            record_event=getattr(self.state, "station_event", None),
            initial=self.state.station_states() if self.state is not None else None,
        )
        self._cv = threading.Condition()
        # With a health keeper, suspect stations come back (or go to quarantine) on their own.
        self._own_health = health is None and stations is None and inventory is not None
        self.publish_http: Any = None  # tests replay recorded forge/chat responses here
        from hillab import plugins
        from hillab.secrets import Broker

        # secrets for trusted runs (decision 0016); the daemon sets its own (one for every run)
        self.secrets: Broker = plugins.secrets_broker(self.config, self.home)
        self._secret_values: set[tuple[str, str]] = set()  # this run's, for redaction
        self._secret_lock = threading.Lock()
        self._redacting = False
        self._redactor_cache: Any = None  # built again when a value is added
        self._start_publish: threading.Thread | None = None
        self.health = health or (
            HealthKeeper(
                self.stations,
                inventory,
                home,
                h,
                on_station=lambda sid, state, detail: self.publisher().station(sid, state, detail),
            )
            if self._own_health
            else None
        )
        self.recoverable_states: tuple[str, ...] = ("suspect",) if self.health is not None else ()
        self._cancel = threading.Event()
        # a run's end goes to its file, then the index: the daemon shares this lock, so an
        # approval or a cancel doesn't act between the two
        self.finish_lock = threading.Lock()
        self.cancelled_by: str | None = None
        # Simulators and the like left by an attempt whose process died with an earlier engine.
        from hillab.station.children import sweep_stale

        left = sweep_stale(self.home.work / "attempts")
        if left:
            self.listener("orphans_killed", {"processes": left})

    # ------------------------------------------------------------------ prepare
    def prepare(self, req: RunRequest) -> PreparedRun:
        lp = load_plan(req.plan_root)
        if self.inventory is not None:  # stations reloaded since (agents) get them too
            apply_lab_labels(self.inventory, {lab.id: lab.labels for lab in self.config.labs})
        if lp.plan is not None:
            check_plan(lp, self.inventory)
        errors = [d for d in lp.diagnostics if d.severity == "error"]
        # "No device for this lab variant" doesn't stop the run: a selected variant's job ends as
        # unschedulable (``Job.no_station``) and the rest runs.
        per_variant = [d for d in errors if d.code == "lab_no_target" and d.subject]
        hard = [d for d in errors if d not in per_variant]
        if hard or lp.plan is None:
            raise RunError("plan has errors:\n" + "\n".join(str(d) for d in hard))
        plan = lp.plan
        try:
            graph = compile_plan(
                plan, req.event, self.inventory, req.filters, plan_hash=lp.plan_hash
            )
        except CompileError as e:
            raise RunError(str(e)) from e
        gaps = {f"{j.test_id}:{j.variant}" for j in graph.jobs if j.no_station}
        for d in per_variant:
            what = "its job can't run, the others do" if d.subject in gaps else "not in this run"
            self.listener("warning", {"message": f"{d.code}: {d.message} ({what})"})
        # where each simulated test runs, against what its simulator needs (decision 0009)
        cannot = []
        for j in graph.jobs:
            if j.kind != "test" or j.runner not in NODE_RUNNERS:
                continue
            f = placement.job_fit(j, plan)
            if f is not None and f.unmet:
                cannot.append(f"{j.test_id}:{j.variant} {f.explain()}")
        if cannot:
            raise RunError(
                "\n".join(sorted(set(cannot))) + "\n(or leave those variants out: --variant)"
            )
        # M4b in progress: in a container runtime, builds run and test-kit native_sim tests
        # do, and oeqa tests (which run kas in their build's runtime themselves); the rest
        # doesn't yet.
        in_container = sorted(
            j.key
            for j in graph.jobs
            if j.runtime is not None
            and j.kind == "test"
            and not (providers.runs_in_runtime(j.provider or "") and j.runner in NODE_RUNNERS)
            and j.runner != "oeqa"
        )
        if in_container:
            raise RunError(
                f"{', '.join(in_container)}: in a container runtime, only test-kit native_sim and bsim "
                "tests run yet (decision 0008, M4b)"
            )
        environments.sweep_container_orphans(
            self, [j.runtime for j in graph.jobs if j.runtime is not None]
        )
        if any(j.variant_kind == "hardware" for j in graph.jobs) and self.inventory is None:
            raise RunError(
                "the selected jobs need hardware but no inventory is configured (--inventory)"
            )

        # with execution.local false, builds run on workers, which resolve their own
        # environments (decision 0015): this daemon only records provenance
        provenance, resolution = self.environments(
            lp, plan, graph, req, here=self.config.execution.local and req.trust == "trusted"
        )
        provenance.build_flags = {b.id: list(b.extra_args) for b in plan.builds}

        run_id = req.run_id or new_id("run")
        run = RunRecord(
            run_id=run_id,
            project=plan.name,
            repo=req.repo or str(lp.root),
            commit=req.commit or provenance.commit,
            ref=req.ref or provenance.ref,
            event=req.event,
            trigger=req.trigger,  # type: ignore[arg-type]
            requested_by=req.requested_by,
            priority=req.priority,
            plan_hash=lp.plan_hash,
            # a commit given to the run is checked out clean; else the tree's own state
            dirty=req.commit is None and provenance.dirty,
            outcome="queued",
            trust=req.trust,
            pr=req.pr,
            author=req.author,
            approval=req.approval,
            ci_url=req.ci_url,
            baseline_run=req.baseline_run,
            partial=partial_filters(req.filters),
        )
        jobs: dict[str, JobState] = {}
        for job in graph.topo_order():
            jid = new_id("job")
            summary = JobSummary(
                job_id=jid,
                key=job.key,
                kind=job.kind,
                test_id=job.test_id,
                build_id=job.build_id,
                variant=job.variant,
                variant_kind=job.variant_kind,
                target=job.target,
            )
            jobs[job.key] = JobState(
                job=job,
                job_id=jid,
                summary=summary,
                retries_left=job.retries,
                broken_retries_left=self.config.health.retry_budget,
            )
            run.jobs.append(summary)
        prepared = PreparedRun(req, lp, plan, graph, run, provenance, jobs, resolution)
        prepared.secret_refusals = self.secrets.check_run(prepared)
        self.results.write_run(run)
        self.results.write_provenance(run_id, provenance)
        for js in jobs.values():
            self._write_repro(prepared, js)
        if self.index is not None:
            self.index.upsert_run(run)
        return prepared

    def environments(
        self, lp: Any, plan: Plan, graph: Any, req: RunRequest, *, here: bool = True
    ) -> tuple[Provenance, Resolution]:
        """The run's provenance, and each selected build's environment (decision 0010), checked
        against the image SDKs, the toolchain pin and the build systems' preflight. ``here``
        False: no build runs on this machine, so only provenance (a worker resolves its own
        build's environment the same way, decision 0015)."""
        provenance = prov.collect(
            lp.root,
            plan.defaults.toolchain,
            plan.defaults.manifest,
            host=here,
            trusted=req.trust == "trusted",
        )
        if not here:
            return provenance, Resolution({}, {}, [])
        # The host's toolchain matters to the builds that run on the host; a container
        # build's is the image's (its digest is in the record).
        host_builds = {
            j.build_id for j in graph.jobs if j.kind == "build" and j.runtime is None and j.build_id
        }
        resolution = environments.resolve(self, lp, plan, graph, provenance, host_builds, req)
        environments.check_image_sdks(self, plan, graph, resolution)
        # a host build of a named Zephyr got the SDK that Zephyr asks for, checked against the
        # pin already; the others use whatever SDK is found, as before environments
        if any(
            b.command is None and b.id in host_builds and b.id not in resolution.sdks
            for b in plan.builds
        ):
            tc = prov.check_toolchain(plan.defaults.toolchain, provenance.tools)
            if not tc.ok:
                raise RunError(f"toolchain check failed: {tc.message}")
        selected = {j.build_id for j in graph.jobs if j.kind == "build"}
        if selected and any(b.command is None for b in plan.builds):
            from hillab.build.systems import system_for

            systems: dict[str, list[Build]] = {}
            for b in plan.builds:
                # a container build's tools are its image's (a sandboxed one's too)
                if b.command is None and b.id in selected and b.id in host_builds:
                    systems.setdefault(system_for(b).name, []).append(b)
            for builds in systems.values():
                if all(b.id in resolution.env_vars for b in builds):
                    continue  # an environment was chosen for each: nothing to find
                problem = system_for(builds[0]).preflight(lp.root)
                if problem:
                    raise RunError(problem)
        return provenance, resolution

    def env_with(self, envs: Resolution, trusted: bool, build_ids: list[str]) -> dict[str, str]:
        env = run_env(self.config, trusted=trusted)
        added: dict[str, str] = {}
        for b in build_ids:
            for k, v in envs.env_vars.get(b, {}).items():
                added.setdefault(k, v)  # the first build's wins (a test's builds normally agree)
        venv = added.pop("HILLAB_VENV", None)
        env |= added
        if venv:
            # a built environment's own Python and west, first on PATH
            env["VIRTUAL_ENV"] = venv
            env["PATH"] = os.pathsep.join([str(Path(venv) / "bin"), env.get("PATH", "")])
            env["HILLAB_WEST"] = str(Path(venv) / "bin" / "west")
        return env

    def _test_builds(self, p: PreparedRun, js: JobState) -> list[str]:
        return [
            dep.job.build_id
            for key in js.job.depends_on
            if (dep := p.jobs.get(key)) is not None
            and dep.job.kind == "build"
            and dep.job.build_id is not None
        ]

    def _write_repro(self, p: PreparedRun, js: JobState) -> None:
        argv = ["hillab", "run", "--event", p.run.event]
        j = js.job
        if j.kind == "build":
            argv += ["--builds-only", "--target", j.target or ""]
        else:
            argv += ["--test", j.test_id or "", "--variant", j.variant or ""]
            if j.target:
                argv += ["--target", j.target]
        if js.station_id or p.request.station:
            argv += ["--station", js.station_id or p.request.station or ""]
        header = f"# commit {p.run.commit or 'unknown'} ({p.run.ref or '-'}); git checkout that commit first"
        path = self.results.write_repro(p.run.run_id, js.job_id, argv, str(p.loaded.root))
        text = path.read_text(encoding="utf-8").replace("set -e\n", f"set -e\n{header}\n", 1)
        path.write_text(text, encoding="utf-8")

    # ------------------------------------------------------------------ execute
    def cancel(self, by: str | None = None) -> None:
        """Stop the run: queued jobs are skipped, running ones stopped (``cancelled``).
        ``by``: someone cancelled it (decision 0023), not the daemon stopping: the record names
        them, and each station still gets its known-good image back after its job."""
        if by is not None:
            self.cancelled_by = by
        self._cancel.set()
        with self._cv:
            self._cv.notify_all()

    def execute(self, p: PreparedRun) -> RunRecord:
        if self._own_health and self.health is not None:
            self.health.start()
        try:
            return self._execute(p)
        finally:
            if self._own_health and self.health is not None:
                self.health.stop()

    def _execute(self, p: PreparedRun) -> RunRecord:
        run = p.run
        run.outcome = "running"
        run.started_at = iso()
        self._save_run(p)
        self.listener("run_started", {"run_id": run.run_id, "jobs": len(p.jobs)})
        # In the background: an unreachable forge mustn't hold up the jobs.
        self._start_publish = threading.Thread(
            target=self._publish, args=(p,), kwargs={"started": True}, daemon=True
        )
        self._start_publish.start()
        self._hold_untrusted(p)
        attempt_secrets.refuse(self, p)
        slots = {
            "build": max(1, self.config.workers.build),
            "host": max(1, self.config.workers.host),
            "emulated": max(1, self.config.workers.emulated),
        }
        in_use = {k: 0 for k in slots}
        threads: list[threading.Thread] = []

        def finished(js: JobState) -> None:
            with self._cv:
                self._cv.notify_all()

        while True:
            with self._cv:
                if self._cancel.is_set():
                    for js in p.jobs.values():
                        if js.status == "queued":
                            self._finish(p, js, "skipped", reason="cancelled")
                pending = [js for js in p.jobs.values() if not js.done]
                if not pending:
                    break
                holds.end_idle(self, p)
                progressed = False
                for js in pending:
                    if js.status != "queued" or time.monotonic() < js.not_before:
                        continue
                    if js.job.no_station:
                        picking.no_station(self, p, js)
                        progressed = True
                        continue
                    if js.confirming:
                        picking.check_confirm(self, p, js)
                        continue
                    blocked = picking.blocked(self, p, js)
                    if blocked == "wait":
                        continue
                    if blocked is not None:
                        self._finish(p, js, "skipped", reason=blocked)
                        progressed = True
                        continue
                    if job_attempts.waits_for_worker(self, p, js):
                        progressed = progressed or js.done
                        continue
                    kind = "build" if js.job.kind == "build" else (js.job.variant_kind or "host")
                    if kind == "hardware" and (roles := picking.lab_roles(self, p, js)):
                        picked = picking.pick_stations(self, p, js, roles)
                        if picked is None:
                            continue
                        js.lab_nodes = {
                            r: (c.station.qualified_id, c.device.role) for r, c in picked.items()
                        }
                        js.station_id = next(iter(js.lab_nodes.values()))[0]
                    elif kind == "hardware":
                        cand = picking.pick_station(self, p, js)
                        if cand is None:
                            continue
                        js.station_id = cand.station.qualified_id
                    else:
                        js.slots = min(self._sim_nodes(p, js), slots[kind])
                        if in_use[kind] + js.slots > slots[kind]:
                            continue
                        in_use[kind] += js.slots
                    js.status = "running"
                    js.summary.status = "running"
                    if js.station_id:
                        js.summary.station_id = js.station_id
                    self._save_run(p)
                    t = threading.Thread(
                        target=self._run_job,
                        args=(p, js, kind, in_use, finished),
                        daemon=True,
                        name=js.job.key,
                    )
                    threads.append(t)
                    t.start()
                    progressed = True
                if not progressed:
                    self._cv.wait(timeout=0.5)
        for t in threads:
            t.join(timeout=5)
        with self._cv:
            for sid in list(p.holds):
                holds.end(self, p, sid)
        for t in p.hold_ends:
            t.join()
        self._complete(p)
        return run

    def _sim_nodes(self, p: PreparedRun, js: JobState) -> int:
        """Simulated nodes this job starts: each takes a worker slot (spec: worker slots)."""
        if js.job.kind != "test" or js.job.variant_kind == "hardware":
            return 1
        test = p.plan.test_by_id(js.job.test_id or "")
        if test is None or test.runner in ("twister", "command"):
            return 1
        return len(p.plan.topology_for(test)[1].nodes)

    def _hold_untrusted(self, p: PreparedRun) -> None:
        """Untrusted runs (D17): hardware jobs wait for approval; in ``trust.untrusted: wait``
        mode every job does. Twister hardware variants flash with Twister's own tooling, past the
        guardrails, so they only run for trusted code (not even approved fork commits)."""
        trust = p.request.trust
        if trust == "trusted":
            return
        hold_all = trust == "untrusted" and self.config.trust.untrusted == "wait"
        refused: dict[str, list[str]] = {}
        with self._cv:
            for js in p.jobs.values():
                j = js.job
                hardware = j.kind == "test" and j.variant_kind == "hardware"
                if hardware and j.runner == "twister":
                    self._finish(p, js, "skipped", reason="trusted_only")
                    refused.setdefault("trusted_only", []).append(j.key)
                elif trust == "untrusted" and (hold_all or hardware):
                    self._finish(p, js, "skipped", reason="pending_approval")
                    refused.setdefault("pending_approval", []).append(j.key)
        if refused:
            from hillab import audit

            audit.emit(
                "run.untrusted_refused",
                actor=audit.SYSTEM,
                subject=audit.Subject("run", p.run.run_id),
                project=self.config.project_of(p.request.repo),
                outcome="refused",
                trust=trust,
                commit=p.request.commit,
                pr=p.request.pr,
                jobs=refused,
            )

    def env(self, p: PreparedRun) -> dict[str, str]:
        """The base environment for this run's builds and tests (util/env.py)."""
        return run_env(self.config, trusted=p.request.trust == "trusted")

    def _run_job(
        self,
        p: PreparedRun,
        js: JobState,
        kind: str,
        in_use: dict[str, int],
        done: Callable[[JobState], None],
    ) -> None:
        try:
            if js.job.kind == "build":
                builds.run_job_build(self, p, js)
            else:
                job_attempts.run_test(self, p, js)
        except Exception as e:  # an engine bug must never hang the run
            self.listener("error", {"job": js.job.key, "error": traceback.format_exc()})
            # its stations too: the error may have come before their release, and a job
            # waiting for one would wait forever
            for sid in {js.station_id, *(s for s, _ in js.lab_nodes.values())} - {None}:
                if self.stations is not None and sid in self.stations.info:
                    self.stations.abandon(sid, js.job_id, f"engine error mid-job: {e}")
            with self._cv:
                self._finish(
                    p,
                    js,
                    "broken",
                    reason="engine_error",
                    diagnosis=DiagnosisRecord(code="engine_error", kind="test", message=str(e)),
                )
        finally:
            with self._cv:
                if kind in in_use:
                    in_use[kind] -= js.slots
            done(js)

    def build_context(
        self,
        *,
        plan: Plan,
        plan_root: Path,
        provenance: Provenance,
        envs: Resolution,
        build: Build,
        run_id: str,
        job_id: str,
        attempt: int,
        timeout_s: float,
        runtime: Any,
        trusted: bool,
        source: str | None = None,
    ) -> BuildContext:
        """What a build runs with on this machine: here, or on a worker (decision 0015)."""
        return BuildContext(
            plan=plan,
            plan_root=plan_root,
            store=self.store,
            work=self.home.work,
            run_id=run_id,
            job_id=job_id,
            attempt=attempt,
            attempt_dir=self.results.attempt_dir(run_id, job_id, attempt),
            environment={
                "toolchain": plan.defaults.toolchain or "",
                **{f"tool.{k}": v for k, v in provenance.tools.items()},
                **({"env": envs.by_build[build.id]} if build.id in envs.by_build else {}),
                **({"zephyr-sdk": envs.sdks[build.id]} if build.id in envs.sdks else {}),
            },
            timeout_s=timeout_s,
            base_env=self.env_with(envs, trusted, [build.id]),
            runtime=runtime,
            workspace=envs.workspaces.get(build.id),
            home_root=self.home.root,
            cpus=self.config.builds.cpus,
            memory=self.config.builds.memory,
            accept_licenses=tuple(self.config.builds.accept_licenses),
            source=source,
        )

    def _requeue(self, p: PreparedRun, js: JobState, why: str) -> None:
        js.status = "queued"
        js.summary.status = "queued"
        js.summary.attempts = len(js.attempts)
        js.station_id = None
        js.lab_nodes = {}
        js.not_before = time.monotonic() + 0.1
        self._save_run(p)
        self.listener("job_retry", {"job": js.job.key, "why": why})
        self._cv.notify_all()

    def _finish(
        self,
        p: PreparedRun,
        js: JobState,
        status: str,
        *,
        record: TestRecord | None = None,
        reason: str | None = None,
        diagnosis: DiagnosisRecord | None = None,
    ) -> None:
        self.stations.unwant(js.job_id)
        js.status = status
        s = js.summary
        s.status = status  # type: ignore[assignment]
        s.attempts = len(js.attempts)
        s.reason = reason
        if record is not None:
            s.flaky = record.flaky
            s.flaky_evidence = list(record.flaky_evidence)
            s.flaky_cases = list(record.flaky_cases)
            s.retried_pass = record.retried_pass
            s.muted = record.muted
            s.marginal = record.marginal
            s.diagnoses = sorted({d.code for d in record.diagnoses})
            s.station_id = record.station_id or s.station_id
            s.target = record.target or s.target
            s.artifact = record.artifact or s.artifact
            if reason is None and record.message:
                s.reason = record.message[:300]
        elif js.attempts:
            s.diagnoses = sorted({d.code for d in js.attempts[-1].diagnoses})
        if diagnosis is not None:
            s.diagnoses = sorted({*s.diagnoses, diagnosis.code})
            if record is None and js.job.kind == "test":
                self._synthetic_record(p, js, status, diagnosis, reason)
        if record is None and status == "skipped" and js.job.kind == "test":
            self._synthetic_record(p, js, status, None, reason)
        self._save_run(p)
        if self.index is not None:
            for rec in js.attempts:
                self.index.ingest_record(rec, commit=p.run.commit)
            self.index.upsert_run(p.run)
        self.listener(
            "job_finished",
            {
                "job": js.job.key,
                "status": status,
                "reason": s.reason,
                "station": s.station_id,
                "flaky": s.flaky,
            },
        )
        self._cv.notify_all()

    def _synthetic_record(
        self,
        p: PreparedRun,
        js: JobState,
        status: str,
        diagnosis: DiagnosisRecord | None,
        reason: str | None,
    ) -> None:
        """Skipped and unschedulable jobs still get a record, so history and reports see them.
        It's the attempt that never ran: after any earlier ones, never in place of them, and it
        lasted as long as the job waited for a station or a worker."""
        test = p.plan.test_by_id(js.job.test_id or "")
        waits = [t for t in (js.waiting_since, js.worker_wait_since) if t is not None]
        waited = max(0.0, time.monotonic() - min(waits)) if waits else 0.0
        rec = TestRecord(
            test_id=f"{p.plan.name}/{js.job.test_id}",
            job_id=js.job_id,
            attempt=len(js.attempts) + 1,
            run_id=p.run.run_id,
            variant=js.job.variant,
            provider=js.job.provider,
            runner=js.job.runner,
            target=js.job.target,
            status=status,  # type: ignore[arg-type]
            started_at=iso(utcnow() - timedelta(seconds=waited)),
            duration_ms=int(waited * 1000),
            message=reason,
            diagnoses=[diagnosis] if diagnosis else [],
            labels={
                k: v for k in ("owner", "severity") if test is not None and (v := getattr(test, k))
            },
        )
        self.results.write_record(rec)
        js.attempts.append(rec)

    def _save_run(self, p: PreparedRun) -> None:
        self.results.write_run(p.run)

    def _complete(self, p: PreparedRun) -> None:
        from hillab.records.gates import evaluate_gates

        run = p.run
        run.finished_at = iso()
        if self._cancel.is_set() and any(
            js.summary.reason == "cancelled" for js in p.jobs.values()
        ):
            run.message = f"cancelled by {self.cancelled_by}" if self.cancelled_by else "cancelled"
        evaluate_gates(self, p)
        with self.finish_lock:
            self._save_run(p)
            if self.index is not None:
                self.index.upsert_run(run)
        self.listener("run_finished", {"run_id": run.run_id, "outcome": run.outcome})
        self._after_run(p)

    def publisher(self) -> Any:
        from hillab import plugins

        return plugins.publisher(self.home, self.config, self.publish_http)

    def _publish(self, p: PreparedRun, *, started: bool) -> None:
        """Forge statuses, the PR comment and chat (the publish plug-in's); only for
        configured repos."""
        run = p.run
        pub = self.publisher()
        if not pub.wants(run):
            return
        if started:
            pub.started(run, [g.id for g in p.plan.gates] or ["all-jobs"])
        else:
            previous = None
            if self.index is not None and run.ref:
                rows = [
                    r
                    for r in self.index.find_runs(
                        project=run.project, ref=run.ref, before=run.run_id
                    )
                    if r["trigger"] != "repro"
                ]
                previous = rows[0]["outcome"] if rows else None
            pub.finished(run, previous)
        for err in pub.errors:
            self.listener("error", {"error": f"publish: {err}"})

    def _after_run(self, p: PreparedRun) -> None:
        """Report and adapters; failures here never change the run's outcome."""
        try:
            if self._start_publish is not None:  # "pending" must never land after the final status
                self._start_publish.join(timeout=120)
            self._publish(p, started=False)
        except Exception as e:
            self.listener("error", {"error": f"publish: {e}"})
        from hillab import plugins

        for err in plugins.after_run(self.config, p.loaded.root, p.run):  # git notes, say
            self.listener("error", {"error": f"after the run: {err}"})
        if self.config.report.auto and self.index is not None:
            try:
                from hillab.report.generate import generate

                generate(
                    self.home,
                    self.index,
                    self.config,
                    out=Path(self.config.report.out).expanduser()
                    if self.config.report.out
                    else None,
                )
            except Exception as e:
                self.listener("error", {"error": f"report: {e}"})
