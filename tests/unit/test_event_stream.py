"""The lab's live changes as server-sent events (decision 0023, section 3)."""

from __future__ import annotations

from jigworks.api.events import AGENT_REFRESH_S, Differ, frame, live_jobs


def _snap(stations=None, agents=None, queue=None, runs=None, jobs=None):
    return {
        "status": {
            "stations": stations or {},
            "agents": agents or {},
            "queue": queue or [],
            "running": [],
            "leases": [],
        },
        "runs": runs or [],
        "jobs": jobs or {},
    }


def test_the_first_look_is_a_snapshot_then_only_changes():
    d = Differ()
    first = _snap(stations={"lab/a": {"state": "ready"}})
    assert d.changes(first, 0.0) == [("snapshot", first)]
    assert d.changes(_snap(stations={"lab/a": {"state": "ready"}}), 1.0) == []
    got = d.changes(_snap(stations={"lab/a": {"state": "drained"}, "lab/b": {"state": "ready"}}), 2)
    assert got == [
        ("station", {"id": "lab/a", "station": {"state": "drained"}}),
        ("station", {"id": "lab/b", "station": {"state": "ready"}}),
    ]
    assert d.changes(_snap(stations={"lab/a": {"state": "drained"}}), 3) == [
        ("station", {"id": "lab/b", "station": None})
    ]


def test_an_agents_link_numbers_are_sent_at_most_every_few_seconds():
    def agent(rtt, link="ok", seen=0.5):
        return {"a1": {"link": link, "last_seen_s": seen, "quality": {"rtt_ms": rtt}}}

    d = Differ()
    d.changes(_snap(agents=agent(10)), 0.0)
    assert d.changes(_snap(agents=agent(12, seen=1.5)), 1.0) == []  # only its numbers moved
    got = d.changes(_snap(agents=agent(13)), AGENT_REFRESH_S)
    assert [k for k, _ in got] == ["agent"] and got[0][1]["agent"]["quality"]["rtt_ms"] == 13
    got = d.changes(_snap(agents=agent(13, link="lost")), AGENT_REFRESH_S + 1)  # at once
    assert got[0][1]["agent"]["link"] == "lost"
    assert d.changes(_snap(), AGENT_REFRESH_S + 2) == [("agent", {"name": "a1", "agent": None})]


def test_queue_runs_and_jobs():
    d = Differ()
    d.changes(_snap(runs=[{"id": "r1", "outcome": "running"}]), 0)
    got = d.changes(
        _snap(
            queue=[{"run_id": "r2"}],
            runs=[{"id": "r2", "outcome": "queued"}, {"id": "r1", "outcome": "passed"}],
            jobs={"r1": [{"id": "blink", "state": "passed"}]},
        ),
        1,
    )
    assert [k for k, _ in got] == ["queue", "run", "run", "job"]
    assert [x["run"]["id"] for k, x in got if k == "run"] == ["r1", "r2"]  # oldest first


def test_a_running_runs_jobs_come_from_its_log():
    log = [
        {"kind": "run_started", "data": {"run_id": "r1"}},
        {"kind": "waiting", "data": {"job": "t1", "for": "a worker"}},
        {"kind": "job_started", "data": {"job": "t1", "attempt": 1, "station": "lab/a"}},
        {"kind": "job_started", "data": {"job": "b1", "attempt": 1, "agent": "homelab"}},
        {"kind": "job_finished", "data": {"job": "b1", "status": "passed", "reason": None}},
    ]
    assert live_jobs(log) == [
        {"id": "t1", "state": "running", "detail": "a worker", "attempt": 1, "station": "lab/a"},
        {
            "id": "b1",
            "state": "passed",
            "attempt": 1,
            "agent": "homelab",
            "reason": None,
            "flaky": None,
        },
    ]


def test_a_job_names_the_worker_its_code_went_to():
    """Decision 0026: a test sent to a worker names it, beside any station it holds."""
    log = [
        {"kind": "job_started", "data": {"job": "t1", "attempt": 1, "station": "lab/a"}},
        {"kind": "job_worker", "data": {"job": "t1", "attempt": 1, "agent": "lenovo-trusted"}},
        {"kind": "job_started", "data": {"job": "t2", "attempt": 1}},
        {"kind": "job_worker", "data": {"job": "t2", "attempt": 1, "agent": "homelab"}},
    ]
    assert live_jobs(log) == [
        {
            "id": "t1",
            "state": "running",
            "attempt": 1,
            "station": "lab/a",
            "agent": "lenovo-trusted",
        },
        {"id": "t2", "state": "running", "attempt": 1, "agent": "homelab"},
    ]


def test_frames():
    assert frame("station", {"id": "a"}, 7) == 'id: 7\nevent: station\ndata: {"id":"a"}\n\n'
