"""A run's state while the engine executes it: the request, the prepared run, each job's state, and
the helpers the engine's modules share."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from jigworks.build.environments import Resolution
from jigworks.home import Config
from jigworks.plan.compile import (
    Filters,
    Job,
    JobGraph,
)
from jigworks.plan.loader import LoadedPlan
from jigworks.plan.models import Build, Plan
from jigworks.records.models import (
    JobSummary,
    Provenance,
    RunRecord,
    TestRecord,
    Trust,
)
from jigworks.station.inventory import Station

if TYPE_CHECKING:
    from jigworks.sched.holds import Hold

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


# tests that run where their build did, when it ran on a build agent (they use its work dir);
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
    agent: str | None = None  # the build agent it ran on (its build_dir is there)
    first_seen_fail: bool = False
    queued_at: float = field(default_factory=time.time)
    waiting_since: float | None = None
    boot_failures: list[tuple[str, float]] = field(default_factory=list)  # (station, when)
    confirming: bool = False
    slots: int = 1  # worker slots held while running (a simulated job: one per node)
    # A multi-node topology on the lab: role -> (station, device's inventory role), leased together.
    lab_nodes: dict[str, tuple[str, str]] = field(default_factory=dict)
    reuse_image: bool = False  # this attempt got a held station: boot without writing (D33)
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
    holds: dict[str, Hold] = field(default_factory=dict)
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
    if provider not in ("native_sim", "bsim"):
        return None
    import secrets

    return secrets.randbelow(2**31 - 1) + 1


def partial_filters(f: Filters) -> bool:
    return bool(f.tests or f.variants or f.kinds or f.targets or f.builds_only)


def describe_job(js: JobState) -> str:
    j = js.job
    if j.kind == "build":
        return f"build {j.build_id} @ {j.target}"
    return f"{j.test_id}:{j.variant} @ {js.summary.target or j.target or '?'}"


def audit_lease(
    kind: str, lease_id: str, leased: list[Station], p: Any, js: Any, attempt: int, config: Config
) -> None:
    """A job's lease, granted or released (best effort, decision 0016). ``attempt`` ties it to
    its attempt's record (``jigworks audit reconcile``)."""
    from jigworks import audit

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
