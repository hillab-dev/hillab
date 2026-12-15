"""A job's secrets (decision 0016): which it takes, where they may go, and what its attempt left of
them.

Functions of the engine (``eng``), split from ``engine.py`` (decision 0020, section 6)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from jigworks.records.models import (
    DiagnosisRecord,
    TestRecord,
)
from jigworks.sched.runstate import (
    JobState,
    PreparedRun,
)
from jigworks.secrets import WORKER_REDACTED
from jigworks.util.timefmt import iso

if TYPE_CHECKING:
    from jigworks.sched.engine import Engine


# secrets (decision 0016, section 5) -------------------------------------------------------
def job_secrets(eng: Engine, p: PreparedRun, js: JobState) -> list[str]:
    from jigworks.secrets import job_secrets

    return job_secrets(p, js)


def takes(eng: Engine, p: PreparedRun, js: JobState, worker: Any) -> bool:
    """May this job's secrets go to ``worker``: it registered with ``secrets: true`` and
    every secret's ``workers`` allows it. A job with no secrets: any worker."""
    if not job_secrets(eng, p, js):
        return True
    return bool(getattr(worker, "secrets", False)) and eng.secrets.worker_ok(p, js, worker.name)


def refuse(eng: Engine, p: PreparedRun) -> None:
    """The jobs whose secrets were refused when the run was prepared: broken, never run
    without them. An untrusted run's job held for approval too (decision 0016, section 10)."""
    if not p.secret_refusals:
        return
    with eng._cv:
        for js in p.jobs.values():
            why = p.secret_refusals.get(js.job_id)
            if why is None or (js.done and js.status != "skipped"):
                continue
            js.attempts.clear()  # a hold's placeholder record: replaced
            code, _, message = why.partition(": ")
            eng._finish(
                p,
                js,
                "broken",
                reason=code,
                diagnosis=DiagnosisRecord(code=code, kind="info", message=message),
            )


def secrets_for(
    eng: Engine, p: PreparedRun, js: JobState, n: int, worker: str | None
) -> list[Any] | DiagnosisRecord:
    """The attempt's secrets (``worker`` None: it runs here), or why it can't have them:
    the binding checked again, the value read now, the delivery audited."""
    if not job_secrets(eng, p, js):
        return []
    from jigworks.audit import AuditUnavailable
    from jigworks.secrets import SecretRefused

    try:
        got = eng.secrets.deliveries(p, js, n, worker)
    except SecretRefused as e:
        return DiagnosisRecord(code=e.code, kind="info", message=e.message)
    except AuditUnavailable as e:
        return DiagnosisRecord(
            code="audit_unavailable",
            kind="info",
            message=f"its secrets' delivery couldn't be audited, so none was given: {e}",
        )
    if got:  # until the redaction pass: a start-up after a crash redacts it (leftovers.py)
        from jigworks.secrets.leftovers import mark

        mark(
            eng.results.attempt_dir(p.run.run_id, js.job_id, n),
            eng.secrets.project(p),
            [d.name for d in got],
        )
    with eng._secret_lock:
        new = {(d.name, d.value) for d in got} - eng._secret_values
        if new:
            eng._secret_values |= new
            eng._redactor_cache = None
        wrap, eng._redacting = not eng._redacting, True
    if wrap:  # the run's live events from now on (decision 0016, section 5.3)
        inner = eng.listener

        def redacting(kind: str, data: dict[str, Any]) -> None:
            inner(kind, redactor(eng).obj(data))

        eng.listener = redacting
    return got


def redactor(eng: Engine) -> Any:
    from jigworks.secrets.redact import Redactor

    with eng._secret_lock:
        if eng._redactor_cache is None:
            eng._redactor_cache = Redactor(sorted(eng._secret_values))
        return eng._redactor_cache


def broken(
    eng: Engine, p: PreparedRun, js: JobState, kind: str, n: int, diagnosis: DiagnosisRecord
) -> TestRecord:
    return TestRecord(
        kind=kind,  # type: ignore[arg-type]
        test_id=f"{p.plan.name}/build:{js.job.build_id}"
        if kind == "build"
        else f"{p.plan.name}/{js.job.test_id}",
        job_id=js.job_id,
        attempt=n,
        run_id=p.run.run_id,
        target=js.job.target,
        status="broken",
        started_at=iso(),
        message=diagnosis.message,
        diagnoses=[diagnosis],
    )


def after(
    eng: Engine, p: PreparedRun, js: JobState, n: int, secrets: list[Any], record: TestRecord
) -> None:
    """After an attempt that had secrets: the coordinator's redaction pass (the only one
    for an attempt that ran here) over its files and its record; its artifacts scanned,
    never changed. The record names the secrets it got."""
    if not secrets:
        return
    # what the worker's own pass found (its audit has no sink: it reports them here)
    on_worker = record.environment.pop(WORKER_REDACTED, None)
    r = redactor(eng)
    found = r.tree(eng.results.attempt_dir(p.run.run_id, js.job_id, n))
    found |= r.scan(record.model_dump_json().encode())
    clean = TestRecord.model_validate(r.obj(record.model_dump(mode="json")))
    for f in TestRecord.model_fields:
        setattr(record, f, getattr(clean, f))
    record.environment["secrets"] = sorted({d.name for d in secrets})
    in_artifacts: set[str] = set()
    if record.artifact:
        try:
            files = eng.store.manifest(record.artifact).get("files", {})
        except (OSError, ValueError):
            files = {}
        paths = {
            str(eng.store.path(str(d).removeprefix("sha256:"))): rel for rel, d in files.items()
        }
        for path, names in sorted(r.scan_files(Path(x) for x in paths).items()):
            in_artifacts |= names
            msg = (
                f"artifact file {paths[path]} contains {', '.join(sorted(names))} "
                "(scanned, not changed: rewriting a binary breaks it)"
            )
            record.diagnoses.append(
                DiagnosisRecord(code="secret_in_artifact", kind="info", message=msg)
            )
            eng.listener("warning", {"job": js.job.key, "message": msg})
    if found or in_artifacts:
        from jigworks.secrets import best_effort

        best_effort(
            "secret.redacted",
            subject_id=js.job_id,
            project=eng.config.project_of(p.request.repo),
            names=sorted(found | in_artifacts),
            run=p.run.run_id,
            attempt=n,
            where="coordinator",
            in_artifacts=sorted(in_artifacts),
        )
    names = {d.name for d in secrets} | {"jwt", "jwsess"}  # and tokens (redact.py)
    if isinstance(on_worker, list) and (
        reported := sorted({x for x in on_worker if isinstance(x, str) and x in names})
    ):
        from jigworks.secrets import best_effort

        best_effort(
            "secret.redacted",
            subject_id=js.job_id,
            project=eng.config.project_of(p.request.repo),
            names=reported,
            run=p.run.run_id,
            attempt=n,
            where="worker",
            worker=str(record.environment.get("worker") or record.environment.get("agent") or ""),
        )
    from jigworks.secrets.leftovers import unmark

    unmark(eng.results.attempt_dir(p.run.run_id, js.job_id, n))
    eng.secrets.ended(p.run.run_id, js.job_id, n)
