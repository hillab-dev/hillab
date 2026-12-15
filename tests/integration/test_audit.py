"""The audit log in the daemon (decision 0016, section 6): what it records, GET /audit, and
required events failing closed."""

from __future__ import annotations

import json
import os
import shutil
import stat

import pytest
from fastapi.testclient import TestClient

from jigworks import audit
from jigworks.api.app import create_app
from jigworks.api.tokens import TokenRegistry
from jigworks.home import Config, RepoConfig
from jigworks.integrations.trust import ApprovalLog
from jigworks.records.models import DiagnosisRecord, JobSummary, RunRecord, TestRecord
from jigworks.records.writer import ResultsTree
from jigworks.sched.client import DaemonClient
from jigworks.sched.daemon import Daemon
from jigworks.sched.engine import RunRequest
from jigworks.sched.state import SchedState
from jigworks.service.audit.chain import files, verify
from jigworks.service.audit.query import Filters
from jigworks.service.audit.sink import FileSink
from jigworks.util.ids import new_id

REPO = "https://github.com/acme/fw.git"
SHA = "0f3c2a9d1b7e4c5a6f8e9d0c1b2a3f4e5d6c7b8a"


def config(**kw) -> Config:
    return Config(repos=[RepoConfig(url=REPO)], **kw)


@pytest.fixture
def daemon(home, fake_lab):
    d = Daemon(home, config(), fake_lab, poll=False)
    d.start()
    yield d
    d.stop()


def events(home) -> list[dict]:
    return [json.loads(x) for p in files(home.audit) for x in p.read_text().splitlines()]


def kinds(home) -> list[str]:
    return [e["kind"] for e in events(home)]


def bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


@pytest.mark.plugin("audit")
def test_the_daemon_audits_its_start_runs_leases_and_operators(daemon, home, project):
    assert kinds(home)[0] == "audit.started"
    assert isinstance(audit.current(), FileSink)
    run = DaemonClient(home).submit_and_follow(RunRequest(plan_root=project), None)
    assert run["outcome"] == "passed"
    api = TestClient(create_app(daemon, tcp=False))
    assert api.post("/stations/fake-bench~nrf-a/drain", json={"reason": "hub"}).status_code == 200
    assert api.post("/stations/fake-bench~nrf-a/undrain", json={}).status_code == 200

    got = api.get("/audit").json()
    seen = [e["kind"] for e in got["events"]]
    for k in ("audit.started", "run.submitted", "lease.granted", "lease.released"):
        assert k in seen, seen
    assert seen[-2:] == ["station.drained", "station.returned"]
    drained = got["events"][-2]
    assert drained["subject"] == {"kind": "station", "id": "fake-bench/nrf-a"}
    assert drained["lab"] == "fake-bench" and drained["details"]["reason"] == "hub"
    [submitted] = [e for e in got["events"] if e["kind"] == "run.submitted"]
    assert submitted["subject"]["id"] == run["run_id"]
    lease = next(e for e in got["events"] if e["kind"] == "lease.granted")
    assert lease["actor"]["kind"] == "system" and lease["details"]["run"] == run["run_id"]

    by_run = api.get("/audit", params={"run": run["run_id"]}).json()["events"]
    assert {e["kind"] for e in by_run} >= {"run.submitted", "lease.granted"}
    page = api.get("/audit", params={"limit": 2}).json()
    assert len(page["events"]) == 2 and page["next"] == page["events"][-1]["id"]
    rest = api.get("/audit", params={"after": page["next"], "limit": 1000}).json()
    assert len(rest["events"]) == len(seen) - 2 and rest["next"] is None
    assert api.get("/audit", params={"limit": 1001}).status_code == 422

    status = api.get("/status").json()["audit"]
    assert status["bytes"] > 0 and status["dropped"] == 0 and status["enabled"]

    # a station quarantined by its health
    assert daemon.stations is not None
    daemon.stations.set_state("fake-bench/nrf-b", "health_threshold", "too many failures")
    q = api.get("/audit", params={"kind": "station.quarantined"}).json()["events"]
    assert q and q[0]["subject"]["id"] == "fake-bench/nrf-b"
    assert verify(home.audit).problems == []


@pytest.mark.plugin("audit")
def test_only_admins_read_the_audit_log(daemon):
    api = TestClient(create_app(daemon, tcp=True))
    store = TokenRegistry(daemon.home.tokens)
    _, lab = store.create("lab", ["lab"])
    _, admin = store.create("root", ["admin"])
    assert api.get("/audit").status_code == 401
    r = api.get("/audit", headers=bearer(lab))
    assert r.status_code == 403 and "admin" in r.json()["error"]
    r = api.get("/audit", headers=bearer(admin))
    assert r.status_code == 200 and r.json()["events"][0]["kind"] == "audit.started"


def test_visible_filter():
    from jigworks.api.tokens import TokenEntry
    from jigworks.principal import Principal, from_token, local
    from jigworks.service.audit.routes import visible_filter

    def tok(scopes):
        return from_token(
            TokenEntry(id="t_1", name="x", scopes=scopes, sha256="0", created_at="now")
        )

    assert visible_filter(local()) == (None, None, True)
    assert visible_filter(tok(["admin"])) == (None, None, True)
    assert visible_filter(tok(["lab", "read"])) == ((), (), False)
    assert visible_filter(Principal(kind="person", id="gh:id/1", name="gh:a")) == ((), (), False)


def awaiting(home) -> RunRecord:
    run = RunRecord(
        run_id=new_id("run"),
        project="plan-name",
        repo=REPO,
        commit=SHA,
        event="pr",
        outcome="awaiting_approval",
        trust="untrusted",
        pr=7,
    )
    ResultsTree(home.results).write_run(run)
    return run


def lab_failure(home) -> RunRecord:
    tree = ResultsTree(home.results)
    run = RunRecord(
        run_id=new_id("run"),
        project="plan-name",  # the plan's name: the audit event says the config's project
        repo=REPO,
        commit=SHA,
        event="push",
        outcome="failed",
        jobs=[
            JobSummary(
                job_id="j_1",
                key="t",
                kind="test",
                test_id="smoke",
                variant="hw",
                status="failed",
                diagnoses=["x"],
            )
        ],
    )
    tree.write_run(run)
    tree.write_record(
        TestRecord(
            test_id="fw/smoke",
            job_id="j_1",
            run_id=run.run_id,
            status="failed",
            started_at="2026-12-01T00:00:00Z",
            diagnoses=[DiagnosisRecord(code="x", kind="station")],
        )
    )
    return run


@pytest.mark.plugin("audit")
def test_approve_and_override_fail_closed_without_the_audit_log(daemon, home):
    assert daemon.index is not None
    waiting = awaiting(home)
    daemon.index.upsert_run(waiting)
    failed = lab_failure(home)
    daemon.index.upsert_run(failed)
    _, lab = TokenRegistry(home.tokens).create("lead", ["lab"])
    api = TestClient(create_app(daemon, tcp=True))
    queued = len(daemon.state.queue(("queued", "running", "done")))

    # the audit directory can't be written
    shutil.rmtree(home.audit)
    home.audit.write_text("in the way")
    r = api.post("/approvals", json={"commit": SHA[:10]}, headers=bearer(lab))
    assert r.status_code == 503 and r.json()["error"].startswith("audit_unavailable")
    assert ApprovalLog(home.approvals).get(REPO, SHA) is None
    assert len(daemon.state.queue(("queued", "running", "done"))) == queued
    r = api.post(f"/runs/{failed.run_id}/override", json={"reason": "hub"}, headers=bearer(lab))
    assert r.status_code == 503
    assert ResultsTree(home.results).read_run(failed.run_id).override is None
    # drain is required too
    r = TestClient(create_app(daemon, tcp=False)).post(
        "/stations/fake-bench~nrf-a/drain", json={"reason": "x"}
    )
    assert r.status_code == 503 and daemon.stations is not None
    assert daemon.stations.state("fake-bench/nrf-a") == "ready"

    # back: both go through, and are recorded with who did them
    home.audit.unlink()
    r = api.post("/approvals", json={"commit": SHA[:10]}, headers=bearer(lab))
    assert r.status_code == 200, r.text
    r = api.post(f"/runs/{failed.run_id}/override", json={"reason": "hub"}, headers=bearer(lab))
    assert r.status_code == 200, r.text
    approved, overridden = (e for e in events(home) if e["kind"].startswith("run."))
    assert approved["kind"] == "run.approved" and approved["actor"]["kind"] == "token"
    assert overridden["kind"] == "run.overridden"
    assert overridden["project"] == daemon.config.project_of(REPO) != "plan-name"


@pytest.mark.plugin("audit")
def test_a_cut_log_is_noticed_at_start_and_a_changed_config_recorded(home, fake_lab):
    d = Daemon(home, config(), fake_lab, poll=False)
    d.start()
    for i in range(3):
        audit.emit("run.submitted", actor=audit.SYSTEM, i=i)
    TestClient(create_app(d, tcp=False)).get("/audit")  # the index reads them
    d.stop()
    assert isinstance(audit.current(), audit.NullSink)  # a stopped daemon's sink is gone
    [f] = files(home.audit)
    f.write_text("".join(f.read_text().splitlines(keepends=True)[:-2]))

    d = Daemon(home, config(audit={"keep_days": 30}), fake_lab, poll=False)
    d.start()
    try:
        got = TestClient(create_app(d, tcp=False)).get("/audit").json()["events"]
    finally:
        d.stop()
    seen = [e["kind"] for e in got]
    assert seen[-3:] == ["audit.chain_broken", "config.changed", "audit.started"]
    assert "cut" in got[-3]["details"]["problems"][0]


# ------------------------------------------------------------------ fixes after the M4 review
@pytest.mark.skipif(
    bool(os.environ.get("JIGWORKS_TEST_PG_URL")), reason="the index is in PostgreSQL"
)
def test_the_index_holding_audit_lines_is_private(home, fake_lab):
    from jigworks.records.index import Index

    old = os.umask(0o022)
    try:
        d = Daemon(home, config(), fake_lab, poll=False)
        d.start()
        try:
            audit.emit("auth.login", actor=audit.SYSTEM, client_addr="10.1.2.3", via="web")
            TestClient(create_app(d, tcp=False)).get("/audit")  # the index holds the line
            made = [p for p in home.root.glob("index.db*")]
            assert {p.name for p in made} >= {"index.db", "index.db-wal", "index.db-shm"}
            for p in made:
                assert stat.S_IMODE(p.stat().st_mode) == 0o600, p.name
        finally:
            d.stop()
        # one made before this fix is made private when opened
        for p in home.root.glob("index.db*"):
            os.chmod(p, 0o644)
        Index(home.index_db).engine.dispose()
        for p in home.root.glob("index.db*"):
            assert stat.S_IMODE(p.stat().st_mode) == 0o600, p.name
    finally:
        os.umask(old)


def test_the_config_digest_hmacs_literal_secrets_with_a_private_key(tmp_path):
    from jigworks.home import ForgeConfig, NotifyConfig
    from jigworks.service.audit.store import config_digest, digest_key

    def cfg(secret: str, token: str, url: str, ntfy: str) -> Config:
        return Config(
            repos=[RepoConfig(url=REPO, webhook_secret=secret, forge=ForgeConfig(token=token))],
            notify=[NotifyConfig(kind="ntfy", url=url, token=ntfy)],
        )

    d = tmp_path / "audit"
    key = digest_key(d)
    assert stat.S_IMODE((d / "digest.key").stat().st_mode) == 0o600 and len(key) >= 32
    assert digest_key(d) == key  # made once, then kept
    a = config_digest(cfg("hunter2", "ghp_one", "https://ntfy.sh/topic-a", "tk_a"), key)
    assert a == config_digest(cfg("hunter2", "ghp_one", "https://ntfy.sh/topic-a", "tk_a"), key)
    # swapping one literal secret for another is a change
    for swapped in (
        cfg("hunter3", "ghp_one", "https://ntfy.sh/topic-a", "tk_a"),
        cfg("hunter2", "ghp_two", "https://ntfy.sh/topic-a", "tk_a"),
        cfg("hunter2", "ghp_one", "https://ntfy.sh/topic-b", "tk_a"),
        cfg("hunter2", "ghp_one", "https://ntfy.sh/topic-a", "tk_b"),
    ):
        assert config_digest(swapped, key) != a
    # nothing to guess offline against: without the daemon's key, a guess gives another digest
    assert config_digest(cfg("hunter2", "ghp_one", "https://ntfy.sh/topic-a", "tk_a"), b"") != a
    assert (
        config_digest(cfg("hunter2", "ghp_one", "https://ntfy.sh/topic-a", "tk_a"), b"k" * 32) != a
    )
    # a reference is no secret: changing it is a change
    c = config_digest(cfg("env:HOOK", "ghp_one", "https://ntfy.sh/topic-a", "tk_a"), key)
    e = config_digest(cfg("env:HOOK2", "ghp_one", "https://ntfy.sh/topic-a", "tk_a"), key)
    assert len({a, c, e}) == 3
    # and any other change is too
    assert config_digest(
        Config(repos=[RepoConfig(url=REPO + "x", webhook_secret="hunter2")]), key
    ) != config_digest(Config(repos=[RepoConfig(url=REPO, webhook_secret="hunter2")]), key)


@pytest.mark.plugin("audit")
def test_a_swapped_literal_secret_is_a_config_change_at_start(home, fake_lab):
    for secret in ("hunter2", "hunter3"):
        d = Daemon(
            home, Config(repos=[RepoConfig(url=REPO, webhook_secret=secret)]), fake_lab, poll=False
        )
        d.start()
        d.stop()
    got = events(home)
    assert [e["kind"] for e in got].count("config.changed") == 1
    assert "hunter" not in json.dumps(got)
    assert stat.S_IMODE((home.audit / "digest.key").stat().st_mode) == 0o600


@pytest.mark.plugin("audit")
def test_override_and_approval_events_carry_the_runs_labs(home, fake_lab):
    from jigworks.home import LabConfig
    from jigworks.records.override import OverrideRefused, apply_override
    from jigworks.service.audit.store import daemon_store

    labs = [LabConfig(id="east"), LabConfig(id="west", projects=["fw"])]
    d = Daemon(home, config(labs=labs), fake_lab, poll=False)
    d.start()
    try:
        assert d.index is not None
        bench = d.station_lab("fake-bench/nrf-a")
        assert bench
        tree = ResultsTree(home.results)
        # refused, then allowed: an approval is about every lab that allows the project
        waiting = awaiting(home)
        d.index.upsert_run(waiting)
        with pytest.raises(Exception, match="doesn't act for"):
            d.approve(SHA[:10], by="lead", may=lambda repo: False)
        d.approve(SHA[:10], by="lead")
        # refused, then allowed: an override is about the labs its failed jobs ran in
        failed = lab_failure(home)
        failed.jobs[0].station_id = "fake-bench/nrf-a"
        tree.write_run(failed)
        with pytest.raises(OverrideRefused):
            apply_override(tree, d.index, failed.run_id, by="lead", reason=" ")
        d.override(failed.run_id, by="lead", reason="hub")
        store = daemon_store(d)
        got = [json.loads(x) for x in store.query(Filters(kind="run.*"))[0]]

        def seen_by(lab: str) -> list[tuple[str, str]]:
            found, _ = store.query(Filters(kind="run.*"), visible=((lab,), (), False))
            return [(e["kind"], e["outcome"]) for e in map(json.loads, found)]
    finally:
        d.stop()
    approvals = [e for e in got if e["kind"] == "run.approved"]
    overrides = [e for e in got if e["kind"] == "run.overridden"]
    assert [e["outcome"] for e in approvals] == ["refused", "ok"]
    assert [e["outcome"] for e in overrides] == ["refused", "ok"]
    every = sorted({"east", "west", bench})
    for e in approvals:
        assert e["lab"] == every[0] and e["details"]["labs"] == every
    for e in overrides:
        assert e["lab"] == bench and "labs" not in e["details"]
    # a lab-admin of any of the labs reads them; of another lab, not
    both = [("run.approved", "refused"), ("run.approved", "ok")]
    assert seen_by("west") == both  # not the event's ``lab``: in its ``labs``
    assert seen_by(bench) == [*both, ("run.overridden", "refused"), ("run.overridden", "ok")]
    assert seen_by("north") == []


def test_visible_filter_for_people_with_roles():
    from jigworks.principal import Principal
    from jigworks.service.audit.routes import visible_filter

    def person(*roles: str) -> Principal:
        return Principal(kind="person", id="gh:id/1", name="gh:a", roles=roles)

    assert visible_filter(person("admin")) == (None, None, True)
    assert visible_filter(person("lab-admin:bench", "lab-admin:rack")) == (
        ("bench", "rack"),
        (),
        False,
    )
    assert visible_filter(person("maintainer:fw", "developer:app")) == ((), ("fw",), False)
    assert visible_filter(person("viewer:fw")) == ((), (), False)


def _blocked(home) -> None:
    """The audit directory can't be written."""
    shutil.rmtree(home.audit, ignore_errors=True)
    home.audit.write_text("in the way")


@pytest.mark.plugin("audit")
def test_undrain_fails_closed_without_the_audit_log(daemon, home):
    api = TestClient(create_app(daemon, tcp=False))
    assert api.post("/stations/fake-bench~nrf-a/drain", json={"reason": "x"}).status_code == 200
    assert daemon.stations is not None
    assert daemon.stations.state("fake-bench/nrf-a") == "drained"
    _blocked(home)
    r = api.post("/stations/fake-bench~nrf-a/undrain", json={})
    assert r.status_code == 503 and r.json()["error"].startswith("audit_unavailable")
    assert daemon.stations.state("fake-bench/nrf-a") == "drained"


@pytest.mark.plugin("audit")
def test_offline_drain_undrain_override_and_secret_set_fail_closed(home, fake_lab):
    from typer.testing import CliRunner

    from jigworks.cli import app as cli
    from jigworks.records.index import Index
    from tests.helpers.project import REPO as SRC_REPO

    lab = ["--inventory", str(SRC_REPO / "tests" / "fixtures" / "fake_lab")]
    run = CliRunner()

    def invoke(*args: str, **kw):
        return run.invoke(cli, [*args, "--home", str(home.root)], **kw)

    def state() -> str | None:
        return (
            SchedState(Index(home.index_location))
            .station_states()
            .get("fake-bench/nrf-a", {})
            .get("state")
        )

    _blocked(home)
    r = invoke("lab", "drain", "nrf-a", "-r", "x", *lab)
    assert r.exit_code == 1 and "not done" in r.output, r.output
    assert state() in (None, "ready")

    home.audit.unlink()
    assert invoke("lab", "drain", "nrf-a", *lab).exit_code == 0
    assert state() == "drained"
    _blocked(home)
    r = invoke("lab", "undrain", "nrf-a", *lab)
    assert r.exit_code == 1 and "not done" in r.output, r.output
    assert state() == "drained"

    failed = lab_failure(home)
    r = invoke("override", failed.run_id, "-r", "hub")
    assert r.exit_code == 1 and "override not recorded" in r.output, r.output
    assert ResultsTree(home.results).read_run(failed.run_id).override is None

    r = invoke("secret", "set", "fw", "API_KEY", "--ref", "refs/heads/main", input="s3cret\n")
    assert r.exit_code == 1 and "not done:" in r.output  # a message, not a traceback
    assert r.exception is None or isinstance(r.exception, SystemExit)
    assert not (home.secrets / "fw" / "API_KEY.value").exists()


def test_an_offline_override_finds_a_stations_lab_in_the_inventory(tmp_path):
    """Without the daemon, `jigworks override` names the labs from the inventory the daemon
    would load, as the daemon does: a station id without its lab still has one."""
    from jigworks.cli.override import _offline_lab_of
    from jigworks.home import Home
    from tests.conftest import FIXTURES

    h = Home.resolve(tmp_path / "home").ensure()
    assert _offline_lab_of(h) is None  # no inventory: the qualified id's prefix is all there is
    h.config_path.write_text(f"inventory: {FIXTURES / 'fake_lab'}\n")
    lab_of = _offline_lab_of(h)
    assert lab_of is not None
    assert lab_of("nrf-a") == "fake-bench"
    assert lab_of("fake-bench/nrf-a") == "fake-bench"
    assert lab_of("nope") is None


@pytest.mark.plugin("audit")
def test_reconcile_matches_a_real_daemons_log_and_records(daemon, home, project):
    """The audit log and the results tree a real daemon wrote agree (decision 0018, section
    4); a lease event taken out of the log is a mismatch."""
    from typer.testing import CliRunner

    from jigworks.cli import app as cli
    from jigworks.service.audit.reconcile import reconcile

    run = DaemonClient(home).submit_and_follow(RunRequest(plan_root=project), None)
    assert run["outcome"] == "passed"
    api = TestClient(create_app(daemon, tcp=False))
    assert api.post("/stations/fake-bench~nrf-a/drain", json={"reason": "hub"}).status_code == 200
    assert api.post("/stations/fake-bench~nrf-a/undrain", json={}).status_code == 200
    assert daemon.stations is not None
    daemon.stations.set_state("fake-bench/nrf-b", "health_threshold", "too many failures")

    r = reconcile(home.audit, home.results)
    assert r.mismatches == [], r.mismatches
    assert r.checked["lease"] >= 2 and r.checked["station"] == 3
    granted = [e for e in events(home) if e["kind"] == "lease.granted"]
    assert granted and all(e["details"]["attempt"] == 1 for e in granted)
    out = CliRunner().invoke(cli, ["audit", "reconcile", "--home", str(home.root), "--json"])
    assert out.exit_code == 0, out.output
    assert json.loads(out.output)["data"]["mismatches"] == []

    # a lease.granted taken out: its attempt has none, its release has no grant
    path = files(home.audit)[-1]
    keep = [x for x in path.read_text().splitlines() if granted[0]["id"] not in x]
    path.write_text("\n".join(keep) + "\n")
    r = reconcile(home.audit, home.results)
    assert {m.rule for m in r.mismatches} == {"lease"}
    assert any("has no lease.granted" in m.message for m in r.mismatches)
    out = CliRunner().invoke(cli, ["audit", "reconcile", "--home", str(home.root)])
    assert out.exit_code == 1 and "MISMATCHES" in out.output
