"""A run's state while the engine executes it: the request, the prepared run, each job's state, and
the helpers the engine's modules share."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from hillab.build.environments import Resolution
from hillab.home import Config
from hillab.plan.compile import (
    Filters,
    Job,
    JobGraph,
)
from hillab.plan.loader import LoadedPlan
from hillab.plan.models import Build, Plan
from hillab.records.models import (
    JobSummary,
    Provenance,
    RunRecord,
    TestRecord,
    Trust,
)
from hillab.station.inventory import Station

if TYPE_CHECKING:
    from hillab.sched.holds import ImageHold

Priority = Literal["release", "interactive", "pr", "nightly", "background"]
PRIORITY_VALUE: dict[str, int] = {
    "release": 100,
    "interactive": 80,
    "pr": 50,
    "nightly": 20,
    "background": 10,
}


# Station-kind diagnoses that a firmware that doesn't boot also produces.
BOOT_FAILURE_CODES = {"boot_banner_missing", "console_silent"}
# ... and that a firmware that hangs mid-test also produces (decision 0004).
HANG_CODES = {"console_went_silent"}
CONFIRM_CODES = BOOT_FAILURE_CODES | HANG_CODES
# A Linux board's boot steps (station.linux): retried elsewhere, never confirmed as the code's.
LINUX_BOOT_CODES = {
    "bootloader_timeout",
    "kernel_timeout",
    "kernel_panic",
    "login_timeout",
    "shell_timeout",
    "unexpected_reset",
    "boot_failed",
}
# What only the test can notice: text that didn't come is no driver error, so the station proxy
# never sees it. A sandboxed record is believed about these if its run is trusted (issue 243).
SEEN_BY_THE_TEST = CONFIRM_CODES | LINUX_BOOT_CODES


# tests that run where their build did, when it ran on a worker (they use its work dir);
# in QEMU only: on a lab station they run here, as any test on a board does
REMOTE_RUNNERS = ("ptest", "oeqa")


class RunError(Exception):
    pass


@dataclass
class RunRequest:
    plan_root: Path
    event: str = "manual"
    filters: Filters = field(default_factory=Filters)
    station: str | None = None
    trigger: str = "manual"
    priority: Priority = "interactive"
    repo: str | None = None
    ref: str | None = None
    commit: str | None = None
    run_id: str | None = None
    requested_by: str | None = None
    trust: Trust = "trusted"
    pr: int | None = None
    author: str | None = None
    approval: dict[str, str] | None = None
    baseline_run: str | None = None  # PR runs: the base branch's latest run
    seed: int | None = None  # repro: the simulation seed the original attempt ran with
    # repro: build id -> the environment key the original built against (decision 0010)
    environments: dict[str, str] | None = None
    base_ref: str | None = None  # a PR's base branch: what its secrets' refs match (0016)
    ci_url: str | None = None  # hillab submit: the CI job that started the run


@dataclass
class JobState:
    job: Job
    job_id: str
    summary: JobSummary
    status: str = "queued"  # queued | running | passed | failed | broken | skipped
    attempts: list[TestRecord] = field(default_factory=list)
    excluded_stations: set[str] = field(default_factory=set)
    retries_left: int = 0
    broken_retries_left: int = 0
    not_before: float = 0.0
    station_id: str | None = None
    artifact: str | None = None
    build_dir: str | None = None
    agent: str | None = None  # the worker it ran on (its build_dir is there)
    first_seen_fail: bool = False
    queued_at: float = field(default_factory=time.time)
    waiting_since: float | None = None
    boot_failures: list[tuple[str, float]] = field(default_factory=list)  # (station, when)
    confirming: bool = False
    slots: int = 1  # worker slots held while running (a simulated job: one per node)
    # A multi-node topology on the lab: role -> (station, device's inventory role), leased together.
    lab_nodes: dict[str, tuple[str, str]] = field(default_factory=dict)
    reuse_image: bool = False  # this attempt got a held station: boot without writing (D33)
    # workers that couldn't run an attempt of it: a retry goes to another, if there is one
    failed_workers: set[str] = field(default_factory=set)
    worker_wait_since: float | None = None  # monotonic: waiting for a worker (decision 0015)

    @property
    def done(self) -> bool:
        return self.status in ("passed", "failed", "broken", "skipped")


@dataclass
class PreparedRun:
    request: RunRequest
    loaded: LoadedPlan
    plan: Plan
    graph: JobGraph
    run: RunRecord
    provenance: Provenance
    jobs: dict[str, JobState]
    # decision 0010: each build's environment (key, variables, workspace, SDK)
    envs: Resolution = field(default_factory=lambda: Resolution({}, {}, []))
    # lease reuse (D33): stations kept for the run's next job, and the threads ending holds
    holds: dict[str, ImageHold] = field(default_factory=dict)
    hold_ends: list[threading.Thread] = field(default_factory=list)
    # decision 0016: job id -> why its secrets are refused ("code: message"), from prepare
    secret_refusals: dict[str, str] = field(default_factory=dict)


Listener = Callable[[str, dict[str, Any]], None]


def build_offer(build: Build) -> str:
    """What a worker offers to take this build (``--builds``): its system, or ``command``."""
    return "command" if build.command is not None else build.system


def first_set(*values: int | None) -> int | None:
    return next((v for v in values if v is not None), None)


def sim_seed(provider: str) -> int | None:
    """A fresh seed for a simulated attempt without one, recorded so it can be replayed."""
    from hillab.station.providers import registry as providers

    if not providers.seeded(provider):
        return None
    import secrets

    return secrets.randbelow(2**31 - 1) + 1


def partial_filters(f: Filters) -> bool:
    return bool(f.tests or f.variants or f.kinds or f.targets or f.builds_only or f.job)


def describe_job(js: JobState) -> str:
    j = js.job
    if j.kind == "build":
        return f"build {j.build_id} @ {j.target}"
    return f"{j.test_id}:{j.variant} @ {js.summary.target or j.target or '?'}"


def audit_lease(
    kind: str, lease_id: str, leased: list[Station], p: Any, js: Any, attempt: int, config: Config
) -> None:
    """A job's lease, granted or released (best effort, decision 0016). ``attempt`` ties it to
    its attempt's record (``hillab audit reconcile``)."""
    from hillab import audit

    sids = [st.qualified_id for st in leased]
    audit.emit(
        kind,
        actor=audit.SYSTEM,
        subject=audit.Subject("lease", lease_id),
        lab=(leased[0].lab or None) if leased else None,
        project=config.project_of(p.request.repo),
        run=p.run.run_id,
        job=js.job_id,
        attempt=attempt,
        stations=sids,
    )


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
        ci_url=d.get("ci_url"),
    )
