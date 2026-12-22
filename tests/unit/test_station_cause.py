"""Why a station changed state: a link cause (its agent unreachable or stopping) recorded with
the event, and the report's overview counting a station's own trouble apart from its agent's
outages."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import create_engine, insert, select, text
from sqlalchemy import inspect as sa_inspect

from hillab.records.index import Index, is_db_url
from hillab.records.models import DiagnosisRecord, TestRecord
from hillab.records.schema import station_event_t
from hillab.records.writer import ResultsTree
from hillab.report.overview import agents, cause_of, stations
from hillab.sched.state import SchedState
from hillab.sched.stations import StationBook
from tests.helpers.records import iso
from tests.helpers.report_lab import agent_outage

A, B = "fake-bench/nrf-a", "fake-bench/nrf-b"


def book_on(home, fake_lab, idx):
    state = SchedState(idx)
    return StationBook(
        fake_lab,
        home.locks,
        ResultsTree(home.results),
        persist=state.save_station,
        record_event=state.station_event,
    )


def history(home, sid):
    path = home.results / "stations" / sid.replace("/", "__") / "history.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


# ------------------------------------------------------------------ recording the cause
def test_an_unreachable_agent_marks_its_stations_with_the_cause(home, fake_lab):
    idx = Index(home.index_location)
    book = book_on(home, fake_lab, idx)
    book.set_state(
        A, "station_diagnosis", "agent bee unreachable", cause="agent_unreachable", agent="bee"
    )
    book.note(A, "agent_back", "agent bee reachable again", agent="bee")
    (ev, back) = history(home, A)
    assert (ev["to"], ev["cause"], ev["agent"]) == ("suspect", "agent_unreachable", "bee")
    assert back["agent"] == "bee" and "cause" not in back
    rows = sorted(SchedState(idx).station_events(A), key=lambda r: r["id"])
    assert [(r["kind"], r["cause"], r["agent"]) for r in rows] == [
        ("station_diagnosis->suspect", "agent_unreachable", "bee"),
        ("agent_back", None, "bee"),
    ]


def test_a_station_going_suspect_while_its_agent_is_away_gets_the_cause(home, fake_lab):
    idx = Index(home.index_location)
    book = book_on(home, fake_lab, idx)
    book.agent_of = lambda sid: "bee"
    book.set_state(A, "lease")
    book.reachable = lambda sid: False
    book.set_state(A, "end_lease")
    book.set_state(A, "reset_ok")  # ready, but its agent is away: suspect
    last = history(home, A)[-1]
    assert last["to"] == "suspect" and last["detail"].endswith("its agent is unreachable")
    assert (last["cause"], last["agent"]) == ("agent_unreachable", "bee")


def test_a_failed_canary_has_no_cause(home, fake_lab):
    idx = Index(home.index_location)
    book = book_on(home, fake_lab, idx)
    book.agent_of = lambda sid: "bee"
    book.report_canary(A, False, "no banner")
    last = history(home, A)[-1]
    assert last["to"] == "suspect" and "cause" not in last and "agent" not in last


def _job(*codes: str) -> TestRecord:
    return TestRecord(
        test_id="t",
        job_id="j_1",
        run_id="r_1",
        status="broken",
        started_at="2026-12-21T10:00:00Z",
        diagnoses=[DiagnosisRecord(code=c, kind="station") for c in codes],
    )


def test_a_job_the_link_broke_is_the_agents_and_a_board_fault_the_stations(home, fake_lab):
    idx = Index(home.index_location)
    book = book_on(home, fake_lab, idx)
    book.agent_of = lambda sid: "bee"
    for sid, codes in ((A, ("agent_stopping",)), (B, ("agent_unreachable", "flash_failed"))):
        book.set_state(sid, "lease")
        book.report_job(sid, _job(*codes), teardown_ok=True)
    a, b = history(home, A)[-1], history(home, B)[-1]
    assert (a["to"], a.get("cause"), a.get("agent")) == ("suspect", "agent_stopping", "bee")
    assert (b["to"], b.get("cause")) == ("suspect", None)


def test_a_rebuild_keeps_the_cause(home, fake_lab):
    from hillab.store import rebuild_index

    idx = Index(home.index_location)
    book = book_on(home, fake_lab, idx)
    book.set_state(
        A, "station_diagnosis", "agent bee unreachable", cause="agent_unreachable", agent="bee"
    )
    idx.engine.dispose()
    rebuilt, _ = rebuild_index(home)
    (row,) = SchedState(rebuilt).station_events(A)
    assert (row["cause"], row["agent"]) == ("agent_unreachable", "bee")


# ------------------------------------------------------------------ the overview
NOW = datetime.now(UTC)
SINCE = iso(NOW - timedelta(days=1))
BENCH = ["bench/a", "bench/b", "bench/c", "bench/d"]


def builder(index_location):
    idx = Index(index_location)
    return SimpleNamespace(index=idx, state=SchedState(idx))


def event(b, sid, kind, at, detail="", **kw) -> None:
    row = {"station_id": sid, "at": iso(at), "kind": kind, "job_id": None, "detail": detail}
    with b.index.engine.begin() as c:
        c.execute(insert(station_event_t), [row | kw])


def test_a_coordinator_restart_shows_one_agent_and_no_station(index_location):
    b = builder(index_location)
    agent_outage(b.index, "bee", BENCH, NOW - timedelta(hours=1))
    assert stations(b, SINCE) == []
    (row,) = agents(b, SINCE)
    assert (row["name"], row["times"], row["stations"]) == ("bee", 1, len(BENCH))


def test_outages_split_at_agent_back_and_at_a_long_gap(index_location):
    b = builder(index_location)
    agent_outage(b.index, "bee", BENCH[:2], NOW - timedelta(hours=3))
    agent_outage(b.index, "bee", BENCH[:2], NOW - timedelta(hours=2))
    agent_outage(b.index, "wasp", BENCH[2:], NOW - timedelta(hours=1))
    # a job the link broke, long after: no agent_back came, but it's another outage
    event(
        b, BENCH[0], "station_diagnosis->suspect", NOW - timedelta(minutes=5),
        "agent_unreachable", cause="agent_unreachable", agent="bee",
    )  # fmt: skip
    got = {r["name"]: (r["times"], r["stations"]) for r in agents(b, SINCE)}
    assert got == {"bee": (3, 2), "wasp": (1, 2)}
    assert [r["name"] for r in agents(b, SINCE)] == ["bee", "wasp"]  # the latest first


def test_a_failed_canary_and_a_quarantine_still_show(index_location):
    b = builder(index_location)
    agent_outage(b.index, "bee", BENCH, NOW - timedelta(hours=2))
    event(b, BENCH[0], "canary_fail->suspect", NOW - timedelta(hours=1), "no banner")
    event(b, BENCH[1], "station_diagnosis->suspect", NOW - timedelta(minutes=50), "flash_failed")
    event(b, BENCH[1], "canary_fail->quarantined", NOW - timedelta(minutes=40), "no banner")
    got = {r["id"]: (r["suspect"], r["quarantined"]) for r in stations(b, SINCE)}
    assert got == {BENCH[0]: (1, 0), BENCH[1]: (1, 1)}
    assert [r["times"] for r in agents(b, SINCE)] == [1]


def test_events_from_before_the_cause_are_read_from_their_detail(index_location):
    b = builder(index_location)
    agent_outage(b.index, "bee", BENCH, NOW - timedelta(hours=2), legacy=True)
    agent_outage(b.index, "bee", BENCH, NOW - timedelta(hours=1), legacy=True)
    # a lease that ended in an outage, as the coordinator wrote it then: no agent named
    event(
        b, BENCH[0], "reset_ok->suspect", NOW - timedelta(minutes=59, seconds=50),
        "; its agent is unreachable",
    )  # fmt: skip
    assert stations(b, SINCE) == []
    (row,) = agents(b, SINCE)
    assert (row["name"], row["times"], row["stations"]) == ("bee", 2, len(BENCH))


def test_only_the_old_wording_is_recognised():
    assert cause_of({"kind": "station_diagnosis->suspect", "detail": "agent bee unreachable"}) == (
        "agent_unreachable",
        "bee",
    )
    # a station's own diagnosis that merely mentions an agent is the station's
    assert cause_of({"kind": "canary_fail->suspect", "detail": "agent bee unreachable"}) == (
        None,
        None,
    )
    assert cause_of({"kind": "station_diagnosis->suspect", "detail": "flash_failed"}) == (
        None,
        None,
    )
    # a recorded cause wins over the detail
    assert cause_of(
        {"kind": "x->suspect", "detail": "", "cause": "agent_stopping", "agent": "bee"}
    ) == ("agent_stopping", "bee")


# ------------------------------------------------------------------ migration 6
V5_STATION_EVENT = """
CREATE TABLE meta (key VARCHAR PRIMARY KEY, value TEXT);
INSERT INTO meta VALUES ('schema_version', '5');
CREATE TABLE station_event (id {id}, station_id VARCHAR, at VARCHAR,
  kind VARCHAR, job_id VARCHAR, detail TEXT);
INSERT INTO station_event (station_id, at, kind, job_id, detail) VALUES ('bench/a', '2026-12-20T10:00:00.000Z',
  'station_diagnosis->suspect', NULL, 'agent bee unreachable');
"""


def test_a_v5_index_gains_the_cause_on_either_backend(index_location):
    url = str(index_location) if is_db_url(index_location) else f"sqlite:///{index_location}"
    engine = create_engine(url)
    # as the index's own table: an id the database numbers (SQLite's rowid, Postgres' SERIAL)
    pk = "SERIAL PRIMARY KEY" if engine.dialect.name == "postgresql" else "INTEGER PRIMARY KEY"
    with engine.begin() as c:
        for stmt in V5_STATION_EVENT.format(id=pk).split(";"):
            if stmt.strip():
                c.execute(text(stmt))
    engine.dispose()
    idx = Index(index_location)
    have = {c["name"] for c in sa_inspect(idx.engine).get_columns("station_event")}
    assert {"cause", "agent"} <= have
    with idx.engine.connect() as c:
        (old,) = [dict(r._mapping) for r in c.execute(select(station_event_t))]
    assert (old["cause"], old["agent"]) == (None, None)  # recognised by its detail instead
    assert cause_of(old) == ("agent_unreachable", "bee")
    SchedState(idx).station_event("bench/a", "agent_back", None, "", agent="bee")
    assert SchedState(idx).station_events("bench/a")[0]["agent"] == "bee"
