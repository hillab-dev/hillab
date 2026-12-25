"""The index's versioned migrations (decision 0017, section 2.3)."""

from __future__ import annotations

import sqlite3

import pytest
from sqlalchemy import inspect as sa_inspect

from hillab.records import migrations
from hillab.records.index import Index
from hillab.records.migrations import CURRENT, IndexTooNew, migrate, schema_version
from hillab.sched.state import SchedState

# The index as 0.15 wrote it (schema version 2): no queue.project, none of history's indexes.
V2 = """
CREATE TABLE meta (key VARCHAR PRIMARY KEY, value TEXT);
INSERT INTO meta VALUES ('schema_version', '2');
CREATE TABLE run (id VARCHAR PRIMARY KEY, project VARCHAR, repo VARCHAR, "commit" VARCHAR,
  ref VARCHAR, event VARCHAR, "trigger" VARCHAR, priority VARCHAR, plan_hash VARCHAR,
  outcome VARCHAR, override TEXT, started_at VARCHAR, finished_at VARCHAR, baseline_run VARCHAR);
CREATE TABLE attempt (job_id VARCHAR, n INTEGER, run_id VARCHAR, test_id VARCHAR,
  variant VARCHAR, target VARCHAR, station_id VARCHAR, dut_id VARCHAR, artifact VARCHAR,
  status VARCHAR, flaky BOOLEAN, started_at VARCHAR, duration_ms INTEGER, emulated BOOLEAN,
  PRIMARY KEY (job_id, n));
CREATE TABLE queue (run_id VARCHAR PRIMARY KEY, priority INTEGER, enqueued_at FLOAT,
  state VARCHAR, request TEXT);
INSERT INTO queue VALUES ('r_old', 50, 1.0, 'queued', '{"n": "old"}');
"""


def v2_index(tmp_path):
    path = tmp_path / "v2.db"
    with sqlite3.connect(path) as db:
        db.executescript(V2)
    return path


def stored(path) -> str | None:
    with sqlite3.connect(path) as db:
        row = db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return row[0] if row else None


def test_a_fresh_index_is_current(index_location):
    idx = Index(index_location)
    assert CURRENT == 7
    assert schema_version(idx.engine) == CURRENT
    have = sa_inspect(idx.engine)
    assert "project" in {c["name"] for c in have.get_columns("queue")}
    assert "ix_job_history" in {ix["name"] for ix in have.get_indexes("job")}


def test_a_v2_index_gains_queue_project_and_the_indexes(tmp_path):
    path = v2_index(tmp_path)
    idx = Index(path)
    assert stored(path) == str(CURRENT)
    have = sa_inspect(idx.engine)
    assert "project" in {c["name"] for c in have.get_columns("queue")}
    names = {t: {ix["name"] for ix in have.get_indexes(t)} for t in have.get_table_names()}
    assert {"ix_run_repo"} <= names["run"]
    assert {"ix_attempt_started", "ix_attempt_station_started"} <= names["attempt"]
    # tables the old index didn't have are created whole, with their indexes
    assert "ix_job_history" in names["job"]
    assert "ix_station_event_at" in names["station_event"]
    assert "ix_measurement_series" in names["measurement"]
    # the queued run is still there, with no project; a new one keeps its project
    assert SchedState(idx).claim_next() == ("r_old", {"n": "old"})
    SchedState(idx).enqueue("r_new", 50, {"n": "new"}, project="demo")
    assert [q["project"] for q in SchedState(idx).queue() if q["run_id"] == "r_new"] == ["demo"]


def test_a_version_1_index_runs_every_step(tmp_path):
    # before versions: no meta table, no attempt.emulated
    v1 = V2.split("CREATE TABLE run", 1)[1].replace(", emulated BOOLEAN", "")
    path = tmp_path / "v1.db"
    with sqlite3.connect(path) as db:
        db.executescript("CREATE TABLE run" + v1)
    idx = Index(path)
    assert schema_version(idx.engine) == CURRENT
    assert "emulated" in {c["name"] for c in sa_inspect(idx.engine).get_columns("attempt")}


def test_an_index_from_a_newer_hillab_is_refused(tmp_path):
    path = v2_index(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(CURRENT + 1),))
    with pytest.raises(IndexTooNew, match="written by a newer HIL Lab; upgrade, or rebuild it"):
        Index(path)
    assert stored(path) == str(CURRENT + 1)  # left as it was


def test_a_current_index_is_not_rewritten(tmp_path, monkeypatch):
    path = tmp_path / "i.db"
    Index(path)
    steps: list[int] = []
    monkeypatch.setattr(
        migrations,
        "MIGRATIONS",
        [(n, name, lambda c, d, n=n: steps.append(n)) for n, name, _ in migrations.MIGRATIONS],
    )
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TRIGGER no_writes BEFORE DELETE ON meta BEGIN SELECT RAISE(FAIL, 'x'); END"
        )
        db.execute(
            "CREATE TRIGGER no_inserts BEFORE INSERT ON meta BEGIN SELECT RAISE(FAIL, 'x'); END"
        )
    idx = Index(path)  # would fail if it deleted or inserted the version row
    assert steps == []
    assert migrate(idx.engine) == CURRENT


# ------------------------------------------------------------------ M5 hardening (stream S)
def make_v2(location) -> None:
    """The v2 fixture on either backend (``index_location``: a SQLite path or this test's
    PostgreSQL schema)."""
    from sqlalchemy import create_engine, text

    from hillab.records.index import is_db_url

    url = str(location) if is_db_url(location) else f"sqlite:///{location}"
    engine = create_engine(url)
    with engine.begin() as c:
        for stmt in V2.split(";"):
            if stmt.strip():
                c.execute(text(stmt))
    engine.dispose()


def test_a_v2_index_is_migrated_on_either_backend(index_location):
    make_v2(index_location)
    idx = Index(index_location)
    assert schema_version(idx.engine) == CURRENT
    have = sa_inspect(idx.engine)
    assert "project" in {c["name"] for c in have.get_columns("queue")}
    assert "ix_attempt_started" in {ix["name"] for ix in have.get_indexes("attempt")}
    assert SchedState(idx).claim_next() == ("r_old", {"n": "old"})
    # step 4 (decision 0024): the flaky and mute columns, a diagnosis's scope, the case index
    assert {"retried_pass", "muted"} <= {c["name"] for c in have.get_columns("job")}
    assert "scope" in {c["name"] for c in have.get_columns("diagnosis")}
    if have.has_table("case"):
        assert "ix_case_path" in {ix["name"] for ix in have.get_indexes("case")}
    # step 5: the CI job a submitted run came from
    assert "ci_url" in {c["name"] for c in have.get_columns("run")}


def test_a_version_1_index_is_migrated_on_either_backend(index_location):
    from sqlalchemy import create_engine, text

    from hillab.records.index import is_db_url

    url = str(index_location) if is_db_url(index_location) else f"sqlite:///{index_location}"
    engine = create_engine(url)
    with engine.begin() as c:
        attempt = V2[V2.index("CREATE TABLE attempt") :].split(";", 1)[0]
        c.execute(text(attempt.replace(", emulated BOOLEAN", "")))  # before versions
    engine.dispose()
    idx = Index(index_location)
    assert schema_version(idx.engine) == CURRENT
    assert "emulated" in {c["name"] for c in sa_inspect(idx.engine).get_columns("attempt")}


@pytest.mark.plugin("audit")
def test_every_table_on_the_index_engine_is_made_by_migrate(index_location):
    idx = Index(index_location)
    names = set(sa_inspect(idx.engine).get_table_names())
    assert {"audit", "audit_lab", "audit_file", "session", "run", "meta"} <= names


@pytest.mark.plugin("audit")
def test_a_v2_index_gains_the_audit_and_session_tables(tmp_path):
    path = v2_index(tmp_path)
    idx = Index(path)
    assert {"audit", "session"} <= set(sa_inspect(idx.engine).get_table_names())


@pytest.mark.plugin("auth")
def test_a_v6_index_gains_the_missing_groups_of_sessions_and_people(index_location):
    """An index from before Google and Entra: its people stay logged in, with nothing missing."""
    from sqlalchemy import select, text

    from hillab.service.auth.people import person_t
    from hillab.service.auth.sessions import session_t

    engine = Index(index_location).engine
    with engine.begin() as c:
        for table in ("session", "person"):
            c.execute(text(f"INSERT INTO {table} (id, login) VALUES ('old', 'alice')"))
            for column in ("groups_missing", "hosted_domain"):
                c.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        c.execute(text("UPDATE meta SET value = '6' WHERE key = 'schema_version'"))
    engine.dispose()
    idx = Index(index_location)
    assert schema_version(idx.engine) == CURRENT
    with idx.engine.connect() as c:
        for t in (session_t, person_t):
            (row,) = c.execute(select(t)).mappings()
            assert row["login"] == "alice"
            assert row["groups_missing"] is None and row["hosted_domain"] is None


def test_a_reader_of_a_current_index_takes_no_lock(tmp_path):
    """A busy writer (here: one holding SQLite's write lock) doesn't hold up a reader."""
    import time

    path = tmp_path / "i.db"
    Index(path).engine.dispose()
    writer = sqlite3.connect(path, timeout=0)
    writer.execute("BEGIN IMMEDIATE")
    try:
        t = time.monotonic()
        idx = Index(path)
        assert idx.runs() == []
        assert time.monotonic() - t < 5
    finally:
        writer.rollback()
        writer.close()


def test_two_processes_migrating_at_once_both_succeed(tmp_path):
    import subprocess
    import sys

    for name in ("fresh.db", "v2.db"):
        path = tmp_path / name
        if name == "v2.db":
            path = v2_index(tmp_path)
        code = (
            "import sys; from hillab.records.index import Index; "
            "from hillab.records.migrations import schema_version; "
            "print(schema_version(Index(sys.argv[1]).engine))"
        )
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", code, str(path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(4)
        ]
        outs = [p.communicate(timeout=120) for p in procs]
        assert [p.returncode for p in procs] == [0] * 4, outs
        assert {o.strip() for o, _ in outs} == {str(CURRENT)}
        assert stored(path) == str(CURRENT)


def test_concurrent_migrators_in_threads(index_location, tmp_path):
    import threading

    make_v2(index_location)
    errors: list[BaseException] = []

    def open_it() -> None:
        try:
            Index(index_location).engine.dispose()
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=open_it) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert schema_version(Index(index_location).engine) == CURRENT


def test_too_new_says_how_to_rebuild(tmp_path):
    path = v2_index(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    with pytest.raises(IndexTooNew, match="hillab index rebuild"):
        Index(path)


def test_a_reader_refuses_an_older_index_and_leaves_it(tmp_path):
    from hillab.records.migrations import IndexTooOld

    path = v2_index(tmp_path)
    with pytest.raises(IndexTooOld, match="restart the daemon"):
        Index(path, migrate=False)
    assert stored(path) == "2"
    fresh = tmp_path / "fresh.db"
    assert schema_version(Index(fresh, migrate=False).engine) == CURRENT, "a fresh one is made"
    assert schema_version(Index(path).engine) == CURRENT, "a writer migrates it"
    Index(path, migrate=False)


def test_a_v3_index_gains_the_flaky_columns(tmp_path):
    """Step 4 (decision 0024) on tables that exist: old rows keep NULLs, read as not retried,
    not muted."""
    path = tmp_path / "v3.db"
    with sqlite3.connect(path) as db:
        db.executescript(
            """
            CREATE TABLE meta (key VARCHAR PRIMARY KEY, value TEXT);
            INSERT INTO meta VALUES ('schema_version', '3');
            CREATE TABLE job (id VARCHAR PRIMARY KEY, run_id VARCHAR, "key" VARCHAR,
              kind VARCHAR, test_id VARCHAR, build_id VARCHAR, variant VARCHAR,
              variant_kind VARCHAR, target VARCHAR, station_id VARCHAR, artifact VARCHAR,
              status VARCHAR, flaky BOOLEAN, marginal BOOLEAN, attempts INTEGER, reason TEXT);
            INSERT INTO job (id, run_id, status) VALUES ('j_old', 'r_old', 'failed');
            CREATE TABLE diagnosis (job_id VARCHAR, attempt INTEGER, phase VARCHAR,
              code VARCHAR, kind VARCHAR, message TEXT);
            CREATE TABLE "case" (job_id VARCHAR, attempt INTEGER, path VARCHAR,
              status VARCHAR, duration_ms INTEGER, message TEXT);
            """
        )
    idx = Index(path)
    assert stored(path) == str(CURRENT)
    have = sa_inspect(idx.engine)
    assert {"retried_pass", "muted"} <= {c["name"] for c in have.get_columns("job")}
    assert "scope" in {c["name"] for c in have.get_columns("diagnosis")}
    assert "ix_case_path" in {ix["name"] for ix in have.get_indexes("case")}
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT muted, retried_pass FROM job").fetchall() == [(None, None)]
