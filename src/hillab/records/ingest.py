"""A run's and an attempt's records into the index's tables (``Index`` and its rebuild)."""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import (
    and_,
    delete,
    insert,
)
from sqlalchemy.engine import Connection

from hillab.records.models import CaseRecord, RunRecord, TestRecord
from hillab.records.schema import (
    artifact_t,
    attempt_t,
    case_group_t,
    case_t,
    diagnosis_t,
    job_t,
    measurement_t,
    run_t,
)

log = logging.getLogger("hillab.index")


def upsert_run(c: Connection, run: RunRecord) -> None:
    row = {
        "id": run.run_id,
        "project": run.project,
        "repo": run.repo,
        "commit": run.commit,
        "ref": run.ref,
        "event": run.event,
        "trigger": run.trigger,
        "priority": run.priority,
        "plan_hash": run.plan_hash,
        "dirty": run.dirty,
        "outcome": run.outcome,
        "override": json.dumps(run.override) if run.override else None,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "baseline_run": run.baseline_run,
        "ci_url": run.ci_url,
    }
    c.execute(delete(run_t).where(run_t.c.id == run.run_id))
    c.execute(insert(run_t).values(**row))
    c.execute(delete(job_t).where(job_t.c.run_id == run.run_id))
    if run.jobs:
        c.execute(
            insert(job_t),
            [
                {
                    "id": j.job_id,
                    "run_id": run.run_id,
                    "key": j.key,
                    "kind": j.kind,
                    "test_id": j.test_id,
                    "build_id": j.build_id,
                    "variant": j.variant,
                    "variant_kind": j.variant_kind,
                    "target": j.target,
                    "station_id": j.station_id,
                    "artifact": j.artifact,
                    "status": j.status,
                    "flaky": j.flaky,
                    "retried_pass": j.retried_pass,
                    "flaky_cases": json.dumps(j.flaky_cases) if j.flaky_cases else None,
                    "muted": j.muted,
                    "marginal": j.marginal,
                    "attempts": j.attempts,
                    "reason": j.reason,
                }
                for j in run.jobs
            ],
        )


def ingest_record(c: Connection, rec: TestRecord, commit: str | None) -> None:
    key = (rec.job_id, rec.attempt)
    test_id = rec.test_id
    for t in (attempt_t,):
        c.execute(delete(t).where(and_(t.c.job_id == key[0], t.c.n == key[1])))
    for t in (measurement_t, diagnosis_t, case_t, case_group_t):
        c.execute(delete(t).where(and_(t.c.job_id == key[0], t.c.attempt == key[1])))
    c.execute(
        insert(attempt_t).values(
            job_id=rec.job_id,
            n=rec.attempt,
            run_id=rec.run_id,
            test_id=test_id,
            variant=rec.variant,
            target=rec.target,
            station_id=rec.station_id,
            dut_id=rec.dut_id,
            artifact=rec.artifact,
            status=rec.status,
            flaky=rec.flaky,
            started_at=rec.started_at,
            duration_ms=rec.duration_ms,
            emulated=bool((rec.environment.get("place") or {}).get("emulated")),
        )
    )
    ms = []
    for p in rec.phases:
        for m in p.measurements:
            num = (
                m.value
                if isinstance(m.value, int | float) and not isinstance(m.value, bool)
                else None
            )
            ms.append(
                {
                    "job_id": rec.job_id,
                    "attempt": rec.attempt,
                    "run_id": rec.run_id,
                    "test_id": test_id,
                    "target": rec.target,
                    "variant": rec.variant,
                    "phase": p.name,
                    "name": m.name,
                    "value": num,
                    "text_value": None if num is not None or m.value is None else str(m.value),
                    "unit": m.unit,
                    "display_unit": m.display_unit,
                    "outcome": m.outcome,
                    "marginal": m.is_marginal,
                }
            )
    if ms:
        c.execute(insert(measurement_t), ms)
    if rec.diagnoses:
        c.execute(
            insert(diagnosis_t),
            [
                {
                    "job_id": rec.job_id,
                    "attempt": rec.attempt,
                    "phase": d.phase,
                    "code": d.code,
                    "kind": d.kind,
                    "scope": d.scope,
                    "message": d.message,
                }
                for d in rec.diagnoses
            ],
        )
    cases, groups = flatten_cases(rec.cases)
    if cases:
        c.execute(
            insert(case_t),
            [{"job_id": rec.job_id, "attempt": rec.attempt, **x} for x in cases],
        )
    if groups:
        c.execute(
            insert(case_group_t),
            [{"job_id": rec.job_id, "attempt": rec.attempt, **g} for g in groups],
        )
    if rec.kind == "build" and rec.artifact:
        rom = rec.measurement("build", "rom_bytes")
        ram = rec.measurement("build", "ram_bytes")
        c.execute(delete(artifact_t).where(artifact_t.c.hash == rec.artifact))
        c.execute(
            insert(artifact_t).values(
                hash=rec.artifact,
                build_id=test_id.split("build:", 1)[-1],
                target=rec.target,
                commit=commit,
                rom_bytes=rom.value if rom else None,
                ram_bytes=ram.value if ram else None,
            )
        )


def flatten_cases(cases: list[CaseRecord]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Non-passing leaves, plus per-group counts (passing leaves stay in the record file)."""
    leaves: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []

    def walk(node: CaseRecord, prefix: str) -> dict[str, int]:
        path = f"{prefix}/{node.name}" if prefix else node.name
        if node.is_leaf:
            st = node.status or "skipped"
            if st != "passed":
                leaves.append(
                    {
                        "path": path,
                        "status": st,
                        "duration_ms": node.duration_ms,
                        "message": node.message,
                    }
                )
            return {"passed": 0, "failed": 0, "broken": 0, "skipped": 0, st: 1}
        counts = {"passed": 0, "failed": 0, "broken": 0, "skipped": 0}
        for ch in node.children:
            for k, v in walk(ch, path).items():
                counts[k] = counts.get(k, 0) + v
        groups.append({"path": path, **counts})
        return counts

    for c in cases:
        walk(c, "")
    return leaves, groups
