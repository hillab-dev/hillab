"""``jigworks audit reconcile`` on fixture trees (decision 0018, section 4): each rule's match
and mismatch, the window (--since, a pruned log), the explained gaps and the --json shape."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from jigworks.cli import app as cli
from jigworks.home import Home
from jigworks.records.models import RunRecord, TestRecord
from jigworks.records.writer import ResultsTree
from jigworks.service.audit.chain import encode, file_name, line_hash
from jigworks.service.audit.reconcile import Report, reconcile
from jigworks.util.ids import new_id
from jigworks.util.timefmt import iso

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SHA = "0f3c2a9d1b7e4c5a6f8e9d0c1b2a3f4e5d6c7b8a"
ST = "bench/nrf-a"


def at(s: float) -> str:
    return iso(T0 + timedelta(seconds=s))


class Lab:
    """A home's audit log and results tree, written by hand."""

    def __init__(self, root: Path, first_prev: str | None = None):
        self.home = Home.resolve(root).ensure()
        self.tree = ResultsTree(self.home.results)
        self.prev = first_prev

    # ---------------------------------------------------------------- the log
    def event(
        self,
        t: float,
        kind: str,
        subject: tuple[str, str] | None = None,
        outcome: str = "ok",
        **details: Any,
    ) -> dict[str, Any]:
        ev = {
            "v": 1,
            "id": new_id("audit"),
            "at": at(t),
            "kind": kind,
            "actor": {"kind": "system", "id": "system", "name": "system"},
            "subject": {"kind": subject[0], "id": subject[1]} if subject else None,
            "lab": None,
            "project": None,
            "outcome": outcome,
            "details": details,
            "prev": self.prev,
        }
        line = encode(ev)
        self.prev = line_hash(line)
        self.home.audit.mkdir(parents=True, exist_ok=True)
        with (self.home.audit / file_name(ev["at"])).open("ab") as f:
            f.write(line + b"\n")
        return ev

    def grant(self, t: float, lid: str, run: str, job: str, n: int | None = 1, st: str = ST):
        extra = {"attempt": n} if n is not None else {}
        return self.event(
            t, "lease.granted", ("lease", lid), run=run, job=job, stations=[st], **extra
        )

    def release(self, t: float, lid: str, run: str | None = None, job: str | None = None):
        extra = {"run": run, "job": job, "attempt": 1, "stations": [ST]} if run else {}
        return self.event(t, "lease.released", ("lease", lid), **extra)

    def lease(self, t: float, run: str, job: str, n: int = 1) -> str:
        lid = new_id("lease")
        self.grant(t, lid, run, job, n)
        self.release(t + 30, lid, run, job)
        return lid

    # ---------------------------------------------------------------- the records
    def run(self, rid: str, t: float, **kw: Any) -> RunRecord:
        args: dict[str, Any] = {
            "run_id": rid,
            "project": "fw",
            "event": "push",
            "trigger": "poller",
            "outcome": "passed",
            "started_at": at(t),
            **kw,
        }
        run = RunRecord(**args)
        self.tree.write_run(run)
        return run

    def attempt(
        self,
        rid: str,
        job: str,
        t: float,
        n: int = 1,
        station: str | None = ST,
        secrets: list[str] | None = None,
    ) -> None:
        self.tree.write_record(
            TestRecord(
                test_id="fw/smoke",
                job_id=job,
                attempt=n,
                run_id=rid,
                station_id=station,
                status="passed",
                started_at=at(t),
                environment={"secrets": secrets} if secrets else {},
            )
        )

    def history(self, t: float, kind: str, frm: str, to: str, sid: str = ST) -> None:
        self.tree.append_station_event(
            sid, {"at": at(t), "kind": kind, "from": frm, "to": to, "job_id": None, "detail": ""}
        )

    def check(self, since: str | None = None) -> Report:
        return reconcile(self.home.audit, self.home.results, since)


@pytest.fixture
def lab(tmp_path) -> Lab:
    lab = Lab(tmp_path / "home")
    lab.event(0, "audit.started")
    return lab


def messages(r: Report) -> list[str]:
    return [m.message for m in r.mismatches]


# ---------------------------------------------------------------------- 1. leases
def test_an_attempt_and_its_lease_match(lab):
    lab.run("r1", 10)
    lab.lease(10, "r1", "j1")
    lab.attempt("r1", "j1", 11)
    lab.attempt("r1", "b1", 5, station=None)  # a build: it held nothing
    r = lab.check()
    assert r.ok and r.mismatches == [] and r.checked["lease"] == 2


def test_an_attempt_without_its_grant_and_a_grant_without_its_attempt(lab):
    lab.run("r1", 10)
    lab.attempt("r1", "j1", 11)  # no lease event at all
    lab.lease(20, "r1", "j2")  # no record
    r = lab.check()
    assert not r.ok
    got = messages(r)
    assert any("r1/j1#1 held bench/nrf-a but has no lease.granted" in m for m in got)
    assert any("for r1/j2#1 has no attempt record" in m for m in got)
    assert {m.rule for m in r.mismatches} == {"lease"}


def test_a_grant_without_its_release_and_a_release_without_its_grant(lab):
    lab.run("r1", 10)
    lab.grant(10, "l1", "r1", "j1")
    lab.attempt("r1", "j1", 11)
    lab.release(40, "l2", "r1", "j2")
    lab.attempt("r1", "j2", 30)
    got = messages(lab.check())
    assert any("lease l1" in m and "has no lease.released" in m for m in got)
    assert any("lease l2" in m and "released, never granted" in m for m in got)
    # j2's attempt has no grant either
    assert any("r1/j2#1 held" in m for m in got)


def test_a_lease_naming_another_station_is_a_mismatch(lab):
    lab.run("r1", 10)
    lab.grant(10, "l1", "r1", "j1", st="bench/nrf-b")
    lab.release(20, "l1")
    lab.attempt("r1", "j1", 11)
    (m,) = lab.check().mismatches
    assert "its lease.granted names bench/nrf-b" in m.message and m.station == ST


def test_lease_events_before_they_named_their_attempt_match_by_job(lab):
    lab.run("r1", 10)
    lab.grant(10, "l1", "r1", "j1", n=None)
    lab.release(20, "l1")  # the sweeper's: no run, no job
    lab.attempt("r1", "j1", 11)
    assert lab.check().ok


def test_a_run_still_running_or_lost_or_a_restart_explains_a_lease(lab):
    lab.run("r1", 10, outcome="running")
    lab.grant(10, "l1", "r1", "j1")
    lab.run("r2", 10, outcome="error", message="lost: the coordinator was restored ...")
    lab.grant(12, "l2", "r2", "j1")
    lab.run("r3", 10, finished_at=at(200))
    lab.lease(14, "r3", "j1", n=1)
    lab.attempt("r3", "j1", 15, n=1)
    lab.grant(50, "l3", "r3", "j1", n=2)  # its retry: no record, no release
    lab.event(100, "audit.started")  # the daemon restarted while l3 was held
    r = lab.check()
    assert r.ok, messages(r)
    notes = " | ".join(n.message for n in r.notes)
    assert "still running" in notes and "lost by a restore" in notes
    assert "daemon restarted" in notes
    # a restart after its run finished explains nothing
    lab.run("r4", 300, finished_at=at(400))
    lab.grant(300, "l4", "r4", "j1")
    lab.attempt("r4", "j1", 301)
    lab.event(500, "audit.started")
    (m,) = lab.check().mismatches
    assert "lease l4" in m.message and "has no lease.released" in m.message


def test_a_run_in_process_before_it_was_audited_is_a_note(lab):
    lab.run("r1", 10, trigger="manual")
    lab.attempt("r1", "j1", 11)
    lab.run("r9", 10, trigger="manual")  # host tests only: nothing to check, no note
    lab.attempt("r9", "t1", 11, station=None)
    r = lab.check()
    assert r.ok and r.checked["lease"] == 0
    (n,) = r.notes
    assert n.rule == "run" and n.run == "r1" and "in-process" in n.message
    # one that ran through a daemon is checked
    lab.event(9, "run.submitted", ("run", "r1"))
    assert not lab.check().ok


# ---------------------------------------------------------------------- 2. approvals, overrides
def test_an_approved_run_needs_its_approval_before_its_first_lease(lab):
    approval = {"by": "alice", "at": at(5)}
    lab.run("r1", 10, trust="approved", commit=SHA, repo="u", approval=approval)
    assert "no run.approved names its commit 0f3c2a9d1b7e" in messages(lab.check())[0]
    lab.event(5, "run.approved", ("run", "r0"), commit=SHA, repo="u")
    lab.lease(10, "r1", "j1")
    lab.attempt("r1", "j1", 11)
    r = lab.check()
    assert r.ok and r.checked["approval"] == 1

    late = Lab(lab.home.root.parent / "late")
    late.event(0, "audit.started")
    late.run("r1", 10, trust="approved", commit=SHA, approval={"by": "a", "at": at(5)})
    late.lease(10, "r1", "j1")
    late.attempt("r1", "j1", 11)
    late.event(50, "run.approved", ("run", "r0"), commit=SHA)
    (m,) = late.check().mismatches
    assert m.rule == "approval" and "after its first lease" in m.message


def test_a_refused_approval_or_another_commits_doesnt_count(lab):
    lab.event(5, "run.approved", ("run", "r0"), outcome="refused", commit=SHA)
    lab.event(6, "run.approved", ("run", "r0"), commit="f" * 40)
    lab.run("r1", 10, trust="approved", commit=SHA, approval={"by": "a", "at": at(7)})
    (m,) = lab.check().mismatches
    assert m.rule == "approval"


def test_an_override_and_its_event_both_ways(lab):
    lab.run("r1", 10, outcome="failed", override={"by": "alice", "reason": "hub", "at": at(60)})
    lab.run("r2", 10, outcome="failed")
    lab.event(70, "run.overridden", ("run", "r2"), reason="hub")
    r = lab.check()
    got = messages(r)
    assert any("run r1 was overridden by alice" in m for m in got)
    assert any("run r2's record has no override" in m for m in got)
    lab.event(60, "run.overridden", ("run", "r1"), reason="hub")
    assert len(lab.check().mismatches) == 1


# ---------------------------------------------------------------------- 3. stations
def test_a_stations_history_and_its_events(lab):
    lab.event(10, "station.drained", ("station", ST), reason="hub", by="alice")
    lab.history(300, "drain", "ready", "drained")  # it was busy: drained when its job ended
    lab.event(400, "station.returned", ("station", ST), by="alice")
    lab.history(400, "undrain", "drained", "ready")
    lab.history(500, "health_threshold", "resetting", "quarantined")
    lab.event(500, "station.quarantined", ("station", ST), event="health_threshold")
    lab.history(700, "requalify_pass", "quarantined", "ready")
    lab.event(701, "station.requalified", ("station", ST), state="ready", cycles=3)
    lab.history(800, "lease", "ready", "leased")  # not one of the four
    r = lab.check()
    assert r.ok, messages(r)
    assert r.checked["station"] == 4


def test_a_station_change_without_its_event(lab):
    lab.history(100, "drain", "ready", "drained")
    lab.history(200, "undrain", "drained", "ready")
    lab.history(300, "canary_fail", "suspect", "quarantined")
    lab.history(400, "requalify_fail", "quarantined", "quarantined")
    lab.history(500, "canary_fail", "quarantined", "quarantined")  # already: not a new one
    # an event for another station, or far from the change, doesn't count
    lab.event(300, "station.quarantined", ("station", "bench/nrf-b"))
    lab.event(1000, "station.requalified", ("station", ST))
    got = messages(lab.check())
    assert len(got) == 4
    for want in ("no station.drained", "no station.returned", "no station.quarantined"):
        assert any(want in m for m in got), got
    assert any("no station.requalified" in m for m in got)


# ---------------------------------------------------------------------- 4. secrets
def test_secrets_delivered_and_received(lab):
    lab.run("r1", 10)
    lab.event(10, "secret.delivered", ("job", "j1"), run="r1", attempt=1, names=["A", "B"])
    lab.attempt("r1", "j1", 11, station=None, secrets=["A", "B"])
    r = lab.check()
    assert r.ok and r.checked["secret"] == 2


def test_secrets_without_a_delivery_and_a_delivery_without_its_attempt(lab):
    lab.run("r1", 10)
    lab.attempt("r1", "j1", 11, station=None, secrets=["A"])
    lab.event(20, "secret.delivered", ("job", "j2"), run="r1", attempt=1, names=["A"])
    lab.event(30, "secret.delivered", ("job", "j3"), run="r1", attempt=1, names=["A", "B"])
    lab.attempt("r1", "j3", 31, station=None, secrets=["A"])
    lab.event(40, "secret.delivered", ("job", "j4"), run="r1", attempt=1, names=["A"])
    lab.attempt("r1", "j4", 41, station=None)
    got = messages(lab.check())
    assert any("r1/j1#1 received A but has no secret.delivered" in m for m in got)
    assert any("to r1/j2#1 has no attempt record" in m for m in got)
    assert any("r1/j3#1 received A; its secret.delivered names A, B" in m for m in got)
    assert any("to r1/j4#1: its record names no secrets" in m for m in got)
    assert len(got) == 4


# ---------------------------------------------------------------------- the window
def test_since_limits_both_sides(lab):
    lab.run("r1", 10)
    lab.attempt("r1", "j1", 11)  # no lease: before --since, not checked
    lab.event(20, "secret.delivered", ("job", "j9"), run="r1", attempt=1, names=["A"])
    lab.run("r2", 4000)
    lab.lease(4000, "r2", "j1")
    lab.attempt("r2", "j1", 4001)
    assert not lab.check().ok
    r = lab.check(since=at(3600))
    assert r.ok, messages(r)
    assert r.window == at(3600) and r.checked["lease"] == 2 and r.checked["secret"] == 0


@pytest.mark.plugin("audit")
def test_a_pruned_log_counts_nothing_before_it_as_missing(tmp_path):
    lab = Lab(tmp_path / "home", first_prev="sha256:" + "0" * 64)  # its months before: gone
    lab.run("r0", -86400, trust="approved", commit=SHA, approval={"by": "a", "at": at(-86400)})
    lab.attempt("r0", "j1", -86400)
    lab.history(-86400, "drain", "ready", "drained")
    lab.event(0, "audit.started")
    lab.run("r1", 10)
    lab.attempt("r1", "j1", 11)  # close to the log's start: its grant may be in a pruned month
    lab.run("r2", 600)
    lab.lease(600, "r2", "j1")
    lab.attempt("r2", "j1", 601)
    r = lab.check()
    assert r.ok and r.pruned and r.log_start == at(0), messages(r)
    assert r.checked == {"lease": 2, "approval": 0, "override": 0, "station": 0, "secret": 0}

    out = CliRunner().invoke(cli, ["audit", "reconcile", "--home", str(lab.home.root)])
    assert out.exit_code == 0, out.output
    assert "older months were pruned" in out.output and f"starts at {at(0)}" in out.output


@pytest.mark.plugin("audit")
def test_an_empty_log_checks_nothing(tmp_path):
    lab = Lab(tmp_path / "home")
    lab.run("r1", 10)
    lab.attempt("r1", "j1", 11)
    r = lab.check()
    assert r.ok and sum(r.checked.values()) == 0 and r.log_start is None
    out = CliRunner().invoke(cli, ["audit", "reconcile", "--home", str(lab.home.root)])
    assert out.exit_code == 0 and "the audit log is empty" in out.output


# ---------------------------------------------------------------------- the command
@pytest.mark.plugin("audit")
def test_the_command_lists_mismatches_and_exits_1_and_its_json(lab):
    lab.run("r1", 10)
    lab.attempt("r1", "j1", 11)
    lab.run("r2", 10, outcome="running")
    lab.grant(12, "l2", "r2", "j1")
    home = str(lab.home.root)
    out = CliRunner().invoke(cli, ["audit", "reconcile", "--home", home])
    assert out.exit_code == 1
    assert "lease: attempt r1/j1#1 held bench/nrf-a" in out.output
    assert "note: lease: lease l2" in out.output and "1 MISMATCHES" in out.output

    out = CliRunner().invoke(cli, ["audit", "reconcile", "--home", home, "--json"])
    assert out.exit_code == 1
    doc = json.loads(out.stdout)
    assert doc["schema"] == "jigworks.cli.audit.reconcile/1" and doc["ok"] is False
    data = doc["data"]
    assert set(data) == {
        "since",
        "log_start",
        "pruned",
        "window",
        "events",
        "checked",
        "mismatches",
        "notes",
    }
    (m,) = data["mismatches"]
    assert m == {
        "rule": "lease",
        "message": "attempt r1/j1#1 held bench/nrf-a but has no lease.granted",
        "run": "r1",
        "job": "j1",
        "attempt": 1,
        "station": ST,
    }
    assert data["notes"][0]["run"] == "r2" and data["events"] == 2

    out = CliRunner().invoke(cli, ["audit", "reconcile", "--home", home, "--since", "nope"])
    assert out.exit_code == 2
    out = CliRunner().invoke(cli, ["audit", "reconcile", "--home", home, "--since", "1h"])
    assert out.exit_code == 0  # all of it is older than an hour
