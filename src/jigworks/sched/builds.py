"""A run's builds: here, or on a worker that offers them (decision 0015).

Functions of the engine (``eng``), split from ``engine.py`` (decision 0020, section 6)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jigworks import placement
from jigworks.build.runner import prune_build_dirs, run_build
from jigworks.plan.models import Build
from jigworks.records.models import (
    DiagnosisRecord,
    TestRecord,
)
from jigworks.remote.protocol import SECRETS
from jigworks.sched import attempt_secrets
from jigworks.sched.runstate import (
    JobState,
    PreparedRun,
    build_offer,
)
from jigworks.util.timefmt import iso

if TYPE_CHECKING:
    from jigworks.sched.engine import Engine


# builds ------------------------------------------------------------------------------------
def run_job_build(eng: Engine, p: PreparedRun, js: JobState) -> None:
    build = p.plan.build_by_id(js.job.build_id or "")
    assert build is not None and js.job.target is not None
    n = len(js.attempts) + 1
    agent = worker_for_build(eng, p, build, js.job.target)
    if agent is not None:
        run_remote(eng, p, js, build, agent, n)
        return
    if p.request.trust != "trusted":
        # the sandboxed worker it waited for went away: untrusted code never builds here
        eng._finish(
            p,
            js,
            "broken",
            reason="unschedulable",
            diagnosis=DiagnosisRecord(
                code="no_worker",
                kind="info",
                message="no connected worker with a sandbox took this untrusted build",
            ),
        )
        return
    eng.listener("job_started", {"job": js.job.key, "attempt": n})
    secrets = attempt_secrets.secrets_for(eng, p, js, n, None)
    if isinstance(secrets, DiagnosisRecord):
        with eng._cv:
            eng._finish(p, js, "broken", reason=secrets.code, diagnosis=secrets)
        return
    ctx = eng.build_context(
        plan=p.plan,
        plan_root=p.loaded.root,
        provenance=p.provenance,
        envs=p.envs,
        build=build,
        run_id=p.run.run_id,
        job_id=js.job_id,
        attempt=n,
        timeout_s=js.job.timeout_s,
        runtime=js.job.runtime,
        trusted=p.request.trust == "trusted",
    )
    from jigworks.secrets.deliver import delivered

    with delivered(secrets) as ctx.secrets:
        record = run_build(ctx, build, js.job.target)
    # where it ran (decision 0009): after the build, when a runtime's image is surely here
    record.environment["place"] = placement.record_of(placement.place_of(js.job))
    attempt_secrets.after(eng, p, js, n, secrets, record)
    eng.results.write_record(record)
    with eng._cv:
        js.attempts.append(record)
        js.artifact = record.artifact
        js.build_dir = record.environment.get("build_dir")
        js.summary.artifact = record.artifact
        eng._finish(p, js, record.status, record=record)
    prune_build_dirs(eng.home.work, eng.config.build_cache_size)


# workers (decision 0011, section 4) ---------------------------------------------------
def source_name(eng: Engine, p: PreparedRun) -> str:
    """What names this plan to an agent's work dirs: its repo, or this host and path."""
    import socket

    return p.request.repo or f"{socket.gethostname()}:{p.loaded.root.resolve()}"


def worker_for_build(eng: Engine, p: PreparedRun, build: Build, target: str) -> Any:
    """A connected agent or worker that builds this build's system (``command`` for a
    plan's own build command), preferring one that holds its work dir; None to build
    here."""
    offering = [a for a in eng.connected_workers() if build_offer(build) in a.builds]
    if p.request.trust != "trusted":  # untrusted code: in a sandbox, never here
        offering = [a for a in offering if getattr(a, "sandbox", None)]
    else:
        offering = [a for a in offering if not getattr(a, "untrusted_only", False)]
    if build.secrets:  # only to a worker that takes secrets, and that they're bound to
        js = next(
            (
                j
                for j in p.jobs.values()
                if j.job.kind == "build" and j.job.build_id == build.id and j.job.target == target
            ),
            None,
        )
        offering = [a for a in offering if js is not None and attempt_secrets.takes(eng, p, js, a)]
    if not offering:
        return None
    from jigworks.build import yocto

    wd = yocto.work_dir(Path("/"), p.loaded.root, build.id, target, source_name(eng, p))
    return sorted(offering, key=lambda a: (wd.name not in a.holds, a.name))[0]


def packed_source(eng: Engine, p: PreparedRun) -> tuple[bytes, str]:
    with eng._cv:
        if p.run.run_id not in eng._sources:
            from jigworks.remote.sources import pack

            eng._sources[p.run.run_id] = pack(p.loaded.root)
        return eng._sources[p.run.run_id]


def remote(
    eng: Engine, p: PreparedRun, js: JobState, agent: Any, body: dict[str, Any], n: int
) -> TestRecord | str:
    """Run a job on ``agent``: its record (with attachments and artifacts fetched), or why
    it couldn't."""
    from jigworks.remote.protocol import AgentUnreachable
    from jigworks.remote.sources import SourceTooLarge
    from jigworks.remote.workerclient import (
        RemoteJobFailed,
        fetch_artifact,
        fetch_attachments,
        run_job,
        send_source,
    )
    from jigworks.station.drivers.base import DriverError

    try:
        blob, digest = packed_source(eng, p)
        send_source(agent, blob, digest)
        body = {
            **body,
            "run_id": p.run.run_id,
            "job_id": js.job_id,
            "attempt": n,
            "source": digest,
            "plan": p.loaded.path.name,
        }
        raw = run_job(agent, body, time.monotonic() + js.job.timeout_s + 900, cancelled=eng._cancel)
        record = TestRecord.model_validate(raw)
        got = fetch_attachments(
            agent,
            f"{js.job_id}-{n}",
            eng.results.attempt_dir(p.run.run_id, js.job_id, n) / "attachments",
        )
        record.attachments = sorted(set(record.attachments) | {f"attachments/{g}" for g in got})
        if record.artifact:
            fetch_artifact(agent, record.artifact, eng.store)
    except (RemoteJobFailed, AgentUnreachable, DriverError, SourceTooLarge, OSError) as e:
        if isinstance(e, DriverError) and e.code == "secrets_refused":
            # the worker's own check (decision 0016, section 5.2): no retry elsewhere
            return attempt_secrets.broken(
                eng,
                p,
                js,
                str(body.get("kind") or "test"),
                n,
                DiagnosisRecord(
                    code="secrets_refused", kind="info", message=f"agent {agent.name}: {e}"
                ),
            )
        return f"agent {agent.name}: {e}"
    record.environment["agent"] = agent.name
    return record


def worker_broken(
    eng: Engine, p: PreparedRun, js: JobState, kind: str, test_id: str, n: int, why: str
) -> TestRecord:
    return TestRecord(
        kind=kind,  # type: ignore[arg-type]
        test_id=test_id,
        job_id=js.job_id,
        attempt=n,
        run_id=p.run.run_id,
        target=js.job.target,
        status="broken",
        started_at=iso(),
        message=why,
        # the lab's fault (retried), but the worker's, not a board's: a station a worker
        # couldn't drive isn't counted against (found on the bench, M6: a worker's upload race
        # quarantined a healthy ESP32-C3)
        diagnoses=[DiagnosisRecord(code="agent_error", kind="station", scope="link", message=why)],
    )


def run_remote(eng: Engine, p: PreparedRun, js: JobState, build: Build, agent: Any, n: int) -> None:
    eng.listener("job_started", {"job": js.job.key, "attempt": n, "agent": agent.name})
    from jigworks.build import environments as envs

    pins = {}
    for build_id, key in (p.request.environments or {}).items():
        if build_id == build.id:
            pins[build_id] = [
                e.model_dump(mode="json") for e in envs.find(eng.home.envs / "locks", key)
            ]
    body = {
        "kind": "build",
        "system": build_offer(build),
        "source_name": source_name(eng, p),
        "build_id": build.id,
        "target": js.job.target,
        "timeout_s": js.job.timeout_s,
        "trusted": p.request.trust == "trusted",
        "env_pins": pins,  # repro: exactly these environments (decision 0010)
        "environment": {
            "toolchain": p.plan.defaults.toolchain or "",
            **{f"tool.{k}": v for k, v in p.provenance.tools.items()},
        },
    }
    secrets = attempt_secrets.secrets_for(eng, p, js, n, agent.name)
    if isinstance(secrets, DiagnosisRecord):
        got: TestRecord | str = attempt_secrets.broken(eng, p, js, "build", n, secrets)
    else:
        if secrets:
            body[SECRETS] = [d.to_body() for d in secrets]
        got = remote(eng, p, js, agent, body, n)
        body.pop(SECRETS, None)
    if isinstance(got, TestRecord):
        take_environment(eng, p, build.id, got)
    record = (
        got
        if isinstance(got, TestRecord)
        else worker_broken(eng, p, js, "build", f"{p.plan.name}/build:{build.id}", n, got)
    )
    if isinstance(secrets, list):
        attempt_secrets.after(eng, p, js, n, secrets, record)
    eng.results.write_record(record)
    with eng._cv:
        js.attempts.append(record)
        js.artifact = record.artifact
        js.build_dir = record.environment.get("build_dir")
        js.agent = agent.name
        js.summary.artifact = record.artifact
        eng._finish(p, js, record.status, record=record)


def take_environment(eng: Engine, p: PreparedRun, build_id: str, record: TestRecord) -> None:
    """A worker resolved the build's environment itself (decision 0015): its lock goes in
    the run's provenance and this daemon's locks (``env diff``, repro), its variables stay
    for tests that run on the same worker."""
    from jigworks.build import environments as envs
    from jigworks.records.models import EnvironmentRecord

    raw = record.environment.pop("env_record", None)
    vars_ = record.environment.pop("env_vars", None)
    if not isinstance(raw, dict):
        return
    try:
        env = EnvironmentRecord.model_validate(raw)
    except ValueError:
        return
    with eng._cv:
        p.provenance.environments[env.key] = env
        p.envs.by_build[build_id] = env.key
        if isinstance(vars_, dict):
            p.envs.env_vars[build_id] = {str(k): str(v) for k, v in vars_.items()}
        eng.results.write_provenance(p.run.run_id, p.provenance)
    envs.remember(eng.home.envs / "locks", env)
