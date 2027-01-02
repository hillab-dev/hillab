"""The index's tables (SQLAlchemy Core, one ``metadata``): results, and the scheduler's state
(``sched/state.py``) on the same database. Migrations: ``records/migrations.py``."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from sqlalchemy import (
    Boolean,
    Column,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    false,
    or_,
)
from sqlalchemy import (
    Index as SAIndex,
)

log = logging.getLogger("hillab.index")


metadata = MetaData()


meta_t = Table("meta", metadata, Column("key", String, primary_key=True), Column("value", Text))


run_t = Table(
    "run",
    metadata,
    Column("id", String, primary_key=True),
    Column("project", String, index=True),
    Column("repo", String),
    Column("commit", String, index=True),
    Column("ref", String, index=True),
    Column("event", String),
    Column("trigger", String),
    Column("priority", String),
    Column("plan_hash", String),
    Column("dirty", Boolean),  # decision 0024: not evidence of flakiness on its commit
    Column("outcome", String, index=True),
    Column("override", Text),
    Column("started_at", String, index=True),
    Column("finished_at", String),
    Column("baseline_run", String),
    Column("ci_url", Text),  # the CI job that started it (hillab submit)
    SAIndex("ix_run_repo", "repo"),
)


job_t = Table(
    "job",
    metadata,
    Column("id", String, primary_key=True),
    Column("run_id", String, index=True),
    Column("key", String),
    Column("kind", String),
    Column("test_id", String, index=True),
    Column("build_id", String),
    Column("variant", String),
    Column("variant_kind", String),
    Column("target", String),
    Column("station_id", String, index=True),
    Column("artifact", String),
    Column("status", String),
    Column("flaky", Boolean),
    Column("retried_pass", Boolean),  # decision 0024: passed only on a retry
    Column("flaky_cases", Text),  # decision 0024: JSON list of case paths, or NULL
    Column("muted", String),  # decision 0024: the known issue that muted its failure
    Column("marginal", Boolean),
    Column("attempts", Integer),
    Column("reason", Text),
    SAIndex("ix_job_history", "kind", "test_id", "variant", "target", "run_id"),
)


attempt_t = Table(
    "attempt",
    metadata,
    Column("job_id", String, primary_key=True),
    Column("n", Integer, primary_key=True),
    Column("run_id", String, index=True),
    Column("test_id", String, index=True),
    Column("variant", String),
    Column("target", String),
    Column("station_id", String, index=True),
    Column("dut_id", String),
    Column("artifact", String),
    Column("status", String),
    Column("flaky", Boolean),
    Column("started_at", String),
    Column("duration_ms", Integer),
    Column("emulated", Boolean),  # ran under emulation: its timing isn't native
    SAIndex("ix_attempt_started", "started_at"),
    SAIndex("ix_attempt_station_started", "station_id", "started_at"),
)


measurement_t = Table(
    "measurement",
    metadata,
    Column("job_id", String, index=True),
    Column("attempt", Integer),
    Column("run_id", String, index=True),
    Column("test_id", String, index=True),
    Column("target", String),
    Column("variant", String),
    Column("phase", String),
    Column("name", String, index=True),
    Column("value", Float),
    Column("text_value", Text),
    Column("unit", String),
    Column("display_unit", String),
    Column("outcome", String),
    Column("marginal", Boolean),
    SAIndex("ix_measurement_series", "test_id", "phase", "name", "run_id"),
)


diagnosis_t = Table(
    "diagnosis",
    metadata,
    Column("job_id", String, index=True),
    Column("attempt", Integer),
    Column("phase", String),
    Column("code", String, index=True),
    Column("kind", String),
    Column("scope", String),  # station-kind: board | bench | link (decision 0024)
    Column("message", Text),
)


artifact_t = Table(
    "artifact",
    metadata,
    Column("hash", String, primary_key=True),
    Column("build_id", String),
    Column("target", String),
    Column("commit", String),
    Column("rom_bytes", Integer),
    Column("ram_bytes", Integer),
)


case_t = Table(
    "case",
    metadata,
    Column("job_id", String, index=True),
    Column("attempt", Integer),
    Column("path", String),
    Column("status", String),
    Column("duration_ms", Integer),
    Column("message", Text),
    SAIndex("ix_case_path", "path"),  # a case's history (decision 0024)
)


case_group_t = Table(
    "case_group",
    metadata,
    Column("job_id", String, index=True),
    Column("attempt", Integer),
    Column("path", String),
    Column("passed", Integer),
    Column("failed", Integer),
    Column("broken", Integer),
    Column("skipped", Integer),
)


station_t = Table(
    "station",
    metadata,
    Column("id", String, primary_key=True),
    Column("state", String),
    Column("health", Float),
    Column("jobs_seen", Integer),
    Column("last_used", Float),
    Column("last_canary", Float),
    Column("canary_failures", Integer),
    Column("owner", String),
    Column("drains", Text),  # JSON list: the drain requests in force (schema 8)
    Column("updated_at", String),
)


station_event_t = Table(
    "station_event",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("station_id", String, index=True),
    Column("at", String),
    Column("kind", String),
    Column("job_id", String),
    Column("detail", Text),
    # why, when it isn't the station's own doing: a link code (``agent_unreachable``,
    # ``agent_stopping``) and the agent it names; NULL for the station's own events
    Column("cause", String),
    Column("agent", String),
    SAIndex("ix_station_event_at", "station_id", "at"),
)


lease_t = Table(
    "lease",
    metadata,
    Column("id", String, primary_key=True),
    Column("job_id", String, index=True),
    Column("owner", String),
    Column("granted_at", Float),
    Column("expires_at", Float),
    Column("heartbeat_at", Float),
    Column("state", String, index=True),  # active | released | revoked
)


lease_station_t = Table(
    "lease_station",
    metadata,
    Column("lease_id", String, primary_key=True),
    Column("station_id", String, primary_key=True),
    Column("role", String),
)


queue_t = Table(
    "queue",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("priority", Integer, index=True),
    Column("enqueued_at", Float),
    Column("state", String, index=True),  # queued | running | done
    Column("request", Text),
    Column("project", String),  # the run's policy project, for fair share (schema 3)
)


poll_t = Table(
    "poll_state",
    metadata,
    Column("repo", String, primary_key=True),
    Column("ref", String, primary_key=True),
    Column("sha", String),
    Column("seen_at", String),
)


def repo_in(col: Any, repos: Iterable[str | None]) -> Any:
    """``col IN repos``, with None in ``repos`` matching NULL (a run with no repo)."""
    wanted = set(repos)
    named = sorted(r for r in wanted if r is not None)
    conds: list[Any] = [col.in_(named)] if named else []
    if None in wanted:
        conds.append(col.is_(None))
    return or_(*conds) if conds else false()
