"""Rebuilding the index, the writer lock and the store id (decision 0017, sections 2.4-2.8)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hillab import audit
from hillab.cli import app
from hillab.home import Home
from hillab.principal import SYSTEM, local
from hillab.records import ingest
from hillab.records.index import Index
from hillab.records.migrations import CURRENT
from hillab.records.models import JobSummary, RunRecord, TestRecord
from hillab.records.writer import ResultsTree
from hillab.sched.state import SchedState
from hillab.sched.stations import StationBook
from hillab.sched.writer_lock import MISMATCH, StoreMismatch, WriterBusy, WriterLock
from hillab.service.audit.sink import FileSink
from hillab.store import LOST, rebuild_index, settle_unfinished

PG = bool(os.environ.get("HILLAB_TEST_PG_URL"))


def write_run(home: Home, run_id: str, outcome: str = "passed", records: int = 1) -> None:
    tree = ResultsTree(home.results)
    jobs = [
        JobSummary(job_id=f"j_{run_id}_{i}", key=f"test:t{i}", kind="test") for i in range(records)
    ]
    tree.write_run(
        RunRecord(run_id=run_id, project="demo", event="push", outcome=outcome, jobs=jobs)
    )
    for i in range(records):
        tree.write_record(
            TestRecord(
                test_id=f"demo/t{i}",
                job_id=f"j_{run_id}_{i}",
                run_id=run_id,
                status="passed",
                started_at="2026-12-13T10:00:00Z",
            )
        )


def cli(*args: str):
    return CliRunner().invoke(app, list(args))


# ------------------------------------------------------------------ station state
def test_rebuild_keeps_quarantined_and_drained_stations(home, fake_lab):
    idx = Index(home.index_location)
    book = StationBook(
        fake_lab,
        home.locks,
        ResultsTree(home.results),
        persist=SchedState(idx).save_station,
        record_event=SchedState(idx).station_event,
        initial=SchedState(idx).station_states(),
    )
    a, b = "fake-bench/nrf-a", "fake-bench/nrf-b"
    book.set_state(a, "lease")
    book.set_state(a, "end_lease")
    book.set_state(a, "reset_ok")
    book.set_state(a, "health_threshold", "health 0.2")
    book.set_state(b, "drain", "rework")
    live = {sid: s["state"] for sid, s in SchedState(idx).station_states().items()}
    assert live == {a: "quarantined", b: "drained"}
    events = len(SchedState(idx).station_events(a))
    idx.engine.dispose()

    rebuilt, _ = rebuild_index(home)
    states = SchedState(rebuilt).station_states()
    assert {sid: s["state"] for sid, s in states.items()} == live
    assert states[a]["health"] == 0.0 and states[a]["jobs_seen"] == 0
    assert len(SchedState(rebuilt).station_events(a)) == events
    # back in service: a later rebuild brings it back ready
    book.set_state(b, "undrain")
    rebuilt.engine.dispose()
    assert SchedState(rebuild_index(home)[0]).station_states()[b]["state"] == "ready"


def test_rebuild_keeps_the_drain_requests(home, fake_lab):
    state = SchedState(Index(home.index_location))
    book = StationBook(
        fake_lab,
        home.locks,
        ResultsTree(home.results),
        persist=state.save_station,
        record_event=state.station_event,
    )
    a, b = "fake-bench/nrf-a", "fake-bench/nrf-b"
    book.drain(a, "drained by ann: cable")
    book.drain(a, "drained by bob: update")
    book.end_drains(a, ["drained by ann: cable"])
    assert book.acquire(b, "job-1")
    book.drain(b, "drained by ann: cable")  # waits for the job
    state.index.engine.dispose()

    def drains() -> dict[str, list[str]]:
        rows = SchedState(rebuild_index(home)[0]).station_states()
        return {sid: json.loads(r["drains"] or "[]") for sid, r in rows.items()}

    assert drains() == {a: ["drained by bob: update"], b: ["drained by ann: cable"]}
    book.undrain(a, "back")
    book.undrain(b, "never mind")  # still waiting
    assert drains() == {a: [], b: []}


def test_a_station_left_leased_comes_back_ready(home):
    tree = ResultsTree(home.results)
    tree.append_station_event(
        "lab/a", {"at": "t1", "kind": "lease", "from": "ready", "to": "leased"}
    )
    idx, _ = rebuild_index(home)
    assert SchedState(idx).station_states()["lab/a"]["state"] == "ready"


# ------------------------------------------------------------------ lost runs
def test_settle_unfinished_finishes_lost_runs_file_first(home):
    write_run(home, "r_done")
    write_run(home, "r_queued", outcome="queued")
    write_run(home, "r_running", outcome="running")
    write_run(home, "r_in_queue", outcome="queued")
    write_run(home, "r_waiting", outcome="awaiting_approval")
    idx = Index(home.index_location)
    SchedState(idx).enqueue("r_in_queue", 50, {})
    got = settle_unfinished(home.results, LOST, index=idx)
    assert got == ["r_queued", "r_running"]
    tree = ResultsTree(home.results)
    run = tree.read_run("r_running")
    assert run.outcome == "error" and run.finished_at
    assert run.message == (
        "lost: the coordinator was restored or its index rebuilt while this run was running"
    )
    assert tree.read_run("r_queued").message and "was queued" in (
        tree.read_run("r_queued").message or ""
    )
    assert tree.read_run("r_in_queue").outcome == "queued"
    assert tree.read_run("r_waiting").outcome == "awaiting_approval"
    assert {r["id"]: r["outcome"] for r in idx.runs()}["r_running"] == "error"
    assert settle_unfinished(home.results, LOST, index=idx) == []
    # O's restore passes its own reason; with no index there's no queue: every one is lost
    write_run(home, "r_x", outcome="running")
    assert settle_unfinished(home.results, "restored while {state}") == ["r_in_queue", "r_x"]
    assert tree.read_run("r_x").message == "restored while running"


def test_index_rebuild_settles_and_reports_lost_runs(home):
    write_run(home, "r_1")
    write_run(home, "r_2", outcome="running")
    r = cli("index", "rebuild", "--home", str(home.root), "--json")
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)["data"]
    assert data["lost"] == ["r_2"] and data["counts"]["run"] == 2
    assert ResultsTree(home.results).read_run("r_2").outcome == "error"
    outcomes = {x["id"]: x["outcome"] for x in Index(home.index_location).runs()}
    assert outcomes == {"r_1": "passed", "r_2": "error"}


@pytest.mark.parametrize("works", [True, False])
def test_report_open(home, monkeypatch, works):
    from hillab.util import hostos

    write_run(home, "r_1")
    opened = []
    monkeypatch.setattr(hostos, "open_page", lambda p: opened.append(p) or works)
    site = home.root / "site"
    r = cli("report", "--open", "--home", str(home.root), "--out", str(site))
    assert r.exit_code == 0, r.output  # the report is there, with or without a browser
    assert opened == [site.resolve() / "index.html"] and opened[0].is_file()
    assert ("no browser" in r.output) is not works
    r = cli("report", "--open", "--format", "junit", "--home", str(home.root))
    assert r.exit_code == 2 and len(opened) == 1


# ------------------------------------------------------------------ the writer lock
def test_rebuild_refuses_while_a_daemon_holds_the_writer_lock(home):
    write_run(home, "r_1")
    Index(home.index_location).upsert_run(ResultsTree(home.results).read_run("r_1"))
    held = WriterLock(home).acquire("daemon")
    try:
        for args in (("index", "rebuild"), ("report", "--rebuild-index")):
            r = cli(*args, "--home", str(home.root))
            assert r.exit_code == 2, (args, r.output)
            assert "another HIL Lab process is writing to this home (daemon pid" in r.output
            assert "stop the daemon first" in r.output
        assert Index(home.index_location).counts()["run"] == 1, "nothing dropped"
    finally:
        held.release()
    r = cli("report", "--rebuild-index", "--home", str(home.root), "--out", str(home.root / "site"))
    assert r.exit_code == 0, r.output


@pytest.mark.skipif(not PG, reason="PostgreSQL: one writer per database")
def test_a_second_coordinator_on_the_same_database_is_refused(tmp_path):
    first = Home.resolve(tmp_path / "a").ensure()
    second = Home.resolve(tmp_path / "b").ensure()
    Index(first.index_location).engine.dispose()  # the daemon opens its index first
    held = WriterLock(first).acquire("daemon")
    try:
        with pytest.raises(WriterBusy, match="another coordinator writes to this database"):
            WriterLock(second, connect_wait=0).acquire("daemon")
    finally:
        held.release()
    # released with its connection: the other home can take it now (its index isn't theirs)
    with pytest.raises(StoreMismatch):
        WriterLock(second, connect_wait=0).acquire("daemon")
    WriterLock(second).acquire("index rebuild", check_store=False).release()


@pytest.mark.skipif(not PG, reason="PostgreSQL's connect wait")
def test_an_unreachable_database_is_waited_for_then_refused(tmp_path, monkeypatch):
    from hillab.sched.writer_lock import StoreUnavailable

    home = Home.resolve(tmp_path / "h").ensure()
    monkeypatch.setenv("HILLAB_INDEX_URL", "postgresql+psycopg://x:y@127.0.0.1:9/none")
    t = time.monotonic()
    with pytest.raises(StoreUnavailable, match="can't reach the database"):
        WriterLock(home, connect_wait=1.5).acquire("daemon")
    assert time.monotonic() - t >= 1.0


# ------------------------------------------------------------------ the store id
def test_an_index_of_another_results_tree_is_refused(home, tmp_path):
    idx = Index(home.index_location)
    WriterLock(home).acquire("hillab run").release()  # an index with none takes this home's
    assert idx.store_id() == home.ensure_store_id()
    home.store_id_file.write_text("01OTHERTREE0000000000000000\n")
    with pytest.raises(StoreMismatch, match="this index belongs to another results tree"):
        WriterLock(home).acquire("hillab run")
    # refused, and the home's lock was let go
    WriterLock(home).acquire("index rebuild", check_store=False).release()
    r = cli("index", "rebuild", "--home", str(home.root))
    assert r.exit_code == 0, r.output
    assert Index(home.index_location).store_id() == "01OTHERTREE0000000000000000"
    WriterLock(home).acquire("hillab run").release()
    assert MISMATCH.endswith("point HILLAB_INDEX_URL elsewhere")


def test_the_daemon_refuses_an_index_of_another_tree(home, monkeypatch):
    from hillab.home import Config
    from hillab.sched.daemon import Daemon

    Index(home.index_location).set_store_id("01SOMEONEELSE00000000000000")
    d = Daemon(home, Config(), None, poll=False)
    with pytest.raises(StoreMismatch):
        d.start()
    assert d.writer.fd is None, "the writer lock was let go"


def test_the_daemon_adopts_and_settles_at_start(home, monkeypatch):
    from hillab.home import Config
    from hillab.sched.daemon import Daemon

    write_run(home, "r_lost", outcome="running")
    d = Daemon(home, Config(), None, poll=False)
    d.start()
    try:
        assert d.index is not None and d.index.store_id() == home.ensure_store_id()
        assert ResultsTree(home.results).read_run("r_lost").outcome == "error"
        assert d.store_mirror is None
    finally:
        d.stop()


# ------------------------------------------------------------------ audit, sessions, --check
@pytest.mark.plugin("audit")
def test_rebuild_refills_the_audit_tables_and_keeps_sessions(home):
    from sqlalchemy import func, insert, select

    from hillab.service.audit.store import audit_t, store_for
    from hillab.service.auth.sessions import session_t

    with audit.installed(FileSink(home.audit)):
        audit.emit("station.drained", actor=local("ann"), subject=audit.Subject("station", "b/x"))
        audit.emit("lease.granted", actor=SYSTEM, lab="b", station="b/x")
    idx = Index(home.index_location)
    store_for(idx.engine, home.audit).refill()
    with idx.engine.begin() as c:
        c.execute(insert(session_t).values(id="session_1", sha256="h", kind="web"))
        c.execute(audit_t.delete().where(audit_t.c.kind == "lease.granted"))  # a stale table
    idx.engine.dispose()
    rebuilt, _ = rebuild_index(home)
    with rebuilt.engine.connect() as c:
        assert c.execute(select(func.count()).select_from(audit_t)).scalar_one() == 2
        assert c.execute(select(session_t.c.id)).scalars().all() == ["session_1"]
    r = cli("audit", "verify", "--home", str(home.root))
    assert r.exit_code == 0, r.output


def test_check_finds_a_missing_row(home):
    for i in range(3):
        write_run(home, f"r_{i}")
    rebuild_index(home)[0].engine.dispose()
    r = cli("index", "rebuild", "--check", "--home", str(home.root))
    assert r.exit_code == 0 and "matches" in r.output, r.output
    from hillab.records.schema import run_t

    idx = Index(home.index_location)
    with idx.engine.begin() as c:
        c.execute(run_t.delete().where(run_t.c.id == "r_1"))
    r = cli("index", "rebuild", "--check", "--home", str(home.root))
    assert r.exit_code == 1 and "run: index 2, records 3" in r.output, r.output


def test_rebuild_drops_a_corrupt_sqlite_file(tmp_path):
    home = Home.resolve(tmp_path / "h").ensure()
    if PG:
        pytest.skip("SQLite only")
    write_run(home, "r_1")
    home.index_db.write_bytes(b"not a database at all" * 100)
    idx, _ = rebuild_index(home)
    assert idx.counts()["run"] == 1


def test_rebuilding_two_thousand_runs_is_quick(home):
    for i in range(2000):
        write_run(home, f"r_{i:05d}", records=2)
    t = time.monotonic()
    idx, _ = rebuild_index(home)
    took = time.monotonic() - t
    assert idx.counts()["run"] == 2000 and idx.counts()["attempt"] == 4000
    assert took < 120, f"{took:.0f}s"


def test_store_status(home):
    write_run(home, "r_1")
    rebuild_index(home)
    r = cli("store", "status", "--home", str(home.root), "--json")
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)["data"]
    assert data["backend"] == ("postgresql" if PG else "sqlite")
    assert data["schema_version"] == CURRENT
    assert data["store_id"] == data["results_store_id"] == home.ensure_store_id()
    assert data["counts"]["run"] == 1 and data["mirror"] == {"configured": False}
    r = cli("store", "status", "--home", str(home.root))
    assert "mirror          not configured" in r.output


def test_index_rebuild_into_a_path_takes_the_results_store_id(tmp_path, home):
    write_run(home, "r_1")
    idx = Index.rebuild(tmp_path / "x.db", home.results)
    assert idx.store_id() == home.ensure_store_id()
    assert Path(tmp_path / "x.db").exists()


def test_get_store_from_a_running_daemon(home):
    from hillab.home import Config
    from hillab.sched.client import DaemonClient
    from hillab.sched.daemon import Daemon

    write_run(home, "r_1")
    d = Daemon(home, Config(), None, poll=False)
    d.start()
    try:
        client = DaemonClient(home)
        deadline = time.monotonic() + 10
        while not client.alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        data = client.get("/store")
        assert data["store_id"] == home.ensure_store_id()
        assert data["schema_version"] == CURRENT and data["mirror"] == {"configured": False}
        r = cli("store", "status", "--home", str(home.root), "--json")
        assert r.exit_code == 0 and json.loads(r.output)["data"]["store_id"] == data["store_id"]
    finally:
        d.stop()


# ------------------------------------------------------------------ M5 review
def test_a_rebuild_cut_short_is_refused_until_rebuilt(home, monkeypatch):
    from hillab.sched.writer_lock import RebuildUnfinished

    write_run(home, "r_1")
    tree = ResultsTree(home.results)
    tree.append_station_event(
        "lab/a", {"at": "t", "kind": "quarantine", "from": "ready", "to": "quarantined"}
    )
    rebuild_index(home)[0].engine.dispose()
    WriterLock(home).acquire("hillab run").release()

    def boom(*a, **k):
        raise KeyboardInterrupt  # the rebuild stopped half way (a crash, ^C)

    # a context of its own: monkeypatch.undo() would also undo the PostgreSQL fixture's
    # HILLAB_INDEX_URL, and the rest of the test would look at an empty SQLite file
    with monkeypatch.context() as m:
        m.setattr(ingest, "upsert_run", boom)
        with pytest.raises(KeyboardInterrupt):
            rebuild_index(home)
    with pytest.raises(RebuildUnfinished, match="hillab index rebuild"):
        WriterLock(home).acquire("hillab run")
    from hillab.home import Config
    from hillab.sched.daemon import Daemon

    d = Daemon(home, Config(), None, poll=False)
    with pytest.raises(RebuildUnfinished):
        d.start()
    assert d.writer.fd is None
    r = cli("index", "rebuild", "--home", str(home.root))
    assert r.exit_code == 0, r.output
    WriterLock(home).acquire("hillab run").release()
    idx = Index(home.index_location)
    assert idx.store_id() == home.ensure_store_id()
    assert SchedState(idx).station_states()["lab/a"]["state"] == "quarantined"


def test_a_damaged_run_or_record_is_skipped_and_reported(home):
    write_run(home, "r_1")
    write_run(home, "r_2", records=2)
    write_run(home, "r_3")
    (home.runs / "r_1" / "run.json").write_text("{not json")
    rec = sorted((home.runs / "r_2").rglob("record.json"))[0]
    rec.write_text("[]")
    idx, _ = rebuild_index(home)
    assert idx.counts()["run"] == 2 and idx.counts()["attempt"] == 2
    assert len(idx.rebuild_skipped) == 2
    r = cli("index", "rebuild", "--home", str(home.root), "--json")
    assert r.exit_code == 0, r.output
    assert len(json.loads(r.output)["data"]["skipped"]) == 2


@pytest.mark.plugin("audit")
def test_a_rebuild_clears_audit_rows_and_another_trees_sessions(home, tmp_path):
    from sqlalchemy import func, insert, select

    from hillab.service.audit.store import audit_t
    from hillab.service.auth.sessions import session_t

    with audit.installed(FileSink(home.audit)):
        audit.emit("station.drained", actor=local("ann"), subject=audit.Subject("station", "b/x"))
    rebuild_index(home)[0].engine.dispose()
    idx = Index(home.index_location)
    with idx.engine.begin() as c:
        c.execute(insert(session_t).values(id="session_1", sha256="h", kind="web"))
    idx.engine.dispose()
    # the same index, rebuilt for another results tree with no audit log
    other = Home.resolve(tmp_path / "other")
    other.results.mkdir(parents=True)
    other.store_id_file.write_text("01OTHERTREE0000000000000000\n")
    rebuilt = Index.rebuild(home.index_location, other.results)
    with rebuilt.engine.connect() as c:
        assert c.execute(select(func.count()).select_from(audit_t)).scalar_one() == 0
        assert c.execute(select(session_t.c.id)).scalars().all() == []
    assert rebuilt.store_id() == "01OTHERTREE0000000000000000"


def test_read_only_commands_dont_migrate_an_older_index(home):
    from sqlalchemy import delete, insert

    from hillab.records.migrations import schema_version
    from hillab.records.schema import meta_t

    write_run(home, "r_1")
    rebuild_index(home)[0].engine.dispose()
    idx = Index(home.index_location)
    with idx.engine.begin() as c:  # as an older HIL Lab left it
        c.execute(delete(meta_t).where(meta_t.c.key == "schema_version"))
        c.execute(insert(meta_t).values(key="schema_version", value="2"))
    for args in (
        ("store", "status"),
        ("history", "jobs"),
        ("report", "--out", str(home.root / "site")),
        ("index", "rebuild", "--check"),
        ("status",),
    ):
        r = cli(*args, "--home", str(home.root))
        assert r.exit_code == 2, (args, r.output)
        assert "the index is older than this HIL Lab: restart the daemon" in r.output, args
    assert schema_version(idx.engine) == 2, "left as it was"
    Index(home.index_location)  # a writer migrates it
    assert schema_version(idx.engine) == CURRENT
    r = cli("store", "status", "--home", str(home.root))
    assert r.exit_code == 0, r.output


def test_the_writer_lock_watch_stops_the_daemon_when_the_lock_is_lost(home):
    import threading

    class FakeDb:
        def __init__(self):
            self.held = 1
            self.fail: Exception | None = None

        def execute(self, *a, **k):
            if self.fail:
                raise self.fail
            return self

        def scalar(self):
            return self.held

        def commit(self):
            pass

        def close(self):
            pass

    lock = WriterLock(home)
    stop = threading.Event()
    lock.watch(stop, interval=0.01)
    assert lock._watcher is None, "nothing to watch without a database lock"
    db = FakeDb()
    lock._db = db
    assert lock.check() is None
    db.held = 0
    assert "no longer held" in (lock.check() or "")
    db.held = 1
    db.fail = OSError("server closed the connection unexpectedly\nmore")
    assert lock.check() == (
        "the writer's database connection is gone: server closed the connection unexpectedly"
    )
    db.fail = None
    lock.watch(stop, interval=0.01)
    time.sleep(0.1)
    assert not stop.is_set() and lock.lost is None
    db.held = 0
    assert stop.wait(5) and "no longer held" in (lock.lost or "")
    lock.release()
    assert lock._watcher is None and lock._db is None


@pytest.mark.skipif(not PG, reason="PostgreSQL: the writer's advisory lock")
def test_the_writer_notices_its_database_session_ending(home):
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    lock = WriterLock(home).acquire("daemon")
    try:
        assert lock.check() is None
        pid = lock._db.execute(text("SELECT pg_backend_pid()")).scalar()
        lock._db.commit()
        admin = create_engine(str(home.index_location), poolclass=NullPool)
        with admin.connect() as c:
            c.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
            c.commit()
        admin.dispose()
        assert "connection is gone" in (lock.check() or "")
    finally:
        lock.release()
