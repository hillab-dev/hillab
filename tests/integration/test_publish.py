"""A run publishes statuses, a PR comment and chat messages; overrides and known issues."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hillab.api.app import create_app
from hillab.api.tokens import TokenRegistry
from hillab.cli import app as cli
from hillab.home import (
    Config,
    ForgeConfig,
    HealthConfig,
    Home,
    NotifyConfig,
    RepoConfig,
    ReportConfig,
)
from hillab.plan.compile import Filters
from hillab.records.models import DiagnosisRecord, JobSummary, RunRecord, TestRecord
from hillab.records.override import OverrideRefused, apply_override, refusals
from hillab.records.writer import ResultsTree
from hillab.sched.daemon import Daemon
from hillab.sched.engine import Engine, RunRequest
from hillab.station.drivers.fake import FakeBoard
from tests.helpers.replay import Replay

REPO = "https://github.com/acme/fw.git"
SHA = "0f3c2a9d1b7e4c5a6f8e9d0c1b2a3f4e5d6c7b8a"
SLACK = "https://hooks.slack.com/services/T/B/x"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("GH_TOKEN_TEST", "tok")
    monkeypatch.setenv("SLACK_URL_TEST", SLACK)


def config() -> Config:
    return Config(
        repos=[RepoConfig(url=REPO, forge=ForgeConfig(token="env:GH_TOKEN_TEST"))],
        notify=[NotifyConfig(kind="slack", url="env:SLACK_URL_TEST")],
        health=HealthConfig(canary_idle=None),
        report=ReportConfig(url="https://bench.example/hl", auto=False),
    )


def forge_http() -> Replay:
    return (
        Replay()
        .on("POST", r"/statuses/", 201, "github/status_created.json")
        .on("GET", r"/commits/.*/pulls$", 200, "github/commit_pulls.json")
        .on("GET", r"/issues/42/comments", 200, [])
        .on("POST", r"/issues/42/comments$", 201, "github/comment.json")
        .on("POST", r"hooks\.slack\.com", 200, "ok")
    )


def run(project: Path, home: Home, fake_lab, http: Replay, cfg: Config | None = None, **kw):
    engine = Engine(home, cfg or config(), inventory=fake_lab)
    engine.publish_http = http
    errors: list[str] = []
    engine.listener = lambda k, d: errors.append(d["error"]) if k == "error" else None
    p = engine.prepare(RunRequest(plan_root=project, repo=REPO, ref="main", commit=SHA, **kw))
    record = engine.execute(p)
    assert not errors, errors
    return record


@pytest.mark.plugin("publish")
def test_passing_run_publishes_pending_then_success_and_one_pr_comment(project, home, fake_lab):
    http = forge_http()
    record = run(project, home, fake_lab, http)
    assert record.outcome == "passed"
    statuses = [(c.body["context"], c.body["state"]) for c in http.sent("POST", "/statuses/")]
    assert statuses[0] == ("hillab/demo", "pending")
    assert ("hillab/demo/all-jobs", "pending") in statuses
    assert statuses[-2:] == [("hillab/demo", "success"), ("hillab/demo/all-jobs", "success")]
    final = http.sent("POST", "/statuses/")[-1].body
    assert final["target_url"] == f"https://bench.example/hl/runs/{record.run_id}.html"
    [created] = http.sent("POST", r"/issues/42/comments$")
    assert "### HIL Lab · demo · **passed**" in created.body["body"]
    assert "**Size** (no baseline)" in created.body["body"]
    assert not http.sent("POST", "slack")  # passing on main after nothing: no chat


@pytest.mark.plugin("publish")
def test_failure_on_main_goes_to_chat(project, home, fake_lab):
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "    timeout: 30s\n",
            "    timeout: 30s\n    limits:\n      boot_to_ready: { max: 0s }\n",
            1,
        )
    )
    http = forge_http()
    record = run(project, home, fake_lab, http)
    assert record.outcome == "failed"
    [msg] = http.sent("POST", "slack")
    assert msg.body["text"].startswith("*demo*: `main` @ `0f3c2a9d1b` *failed*")


@pytest.mark.plugin("publish")
def test_lab_failure_can_be_overridden_and_republishes(project, home, fake_lab):
    for b in ("nrf-a", "nrf-b"):
        FakeBoard(b).update(plugged=False)
    http = forge_http()
    record = run(project, home, fake_lab, http)
    assert record.outcome == "incomplete"
    tree = ResultsTree(home.results)
    assert refusals(tree, record) == []

    d = Daemon(home, config(), fake_lab, poll=False)
    d.publish_http = http
    _, lab = TokenRegistry(home.tokens).create("lab-lead", ["lab"])
    _, reader = TokenRegistry(home.tokens).create("dash", ["read"])
    api = TestClient(create_app(d, tcp=True))
    url = f"/runs/{record.run_id}/override"
    body = {"reason": "both boards unplugged for the hub swap"}
    assert (
        api.post(url, json=body, headers={"Authorization": f"Bearer {reader}"}).status_code == 403
    )
    r = api.post(url, json=body, headers={"Authorization": f"Bearer {lab}"})
    assert r.status_code == 200, r.text
    assert r.json()["override"]["by"] == "lab-lead"
    assert r.json()["outcome"] == "incomplete"  # the record keeps the truth
    final = http.sent("POST", "/statuses/")[-2:]
    assert [c.body["state"] for c in final] == ["success", "success"]
    assert final[0].body["description"].startswith("overridden by lab-lead: both boards")

    again = api.post(url, json=body, headers={"Authorization": f"Bearer {lab}"})
    assert again.status_code == 409 and "already overridden" in again.json()["error"]
    assert (
        api.post(
            "/runs/r_nope/override", json=body, headers={"Authorization": f"Bearer {lab}"}
        ).status_code
        == 404
    )


def _write(tree: ResultsTree, diag_kind: str, **run_kw) -> RunRecord:
    run = RunRecord(
        run_id="r_01OVERRIDE",
        project="fw",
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
            ),
        ],
        **run_kw,
    )
    tree.write_run(run)
    tree.write_record(
        TestRecord(
            test_id="fw/smoke",
            job_id="j_1",
            run_id=run.run_id,
            status="failed",
            started_at="2026-12-01T00:00:00Z",
            diagnoses=[
                DiagnosisRecord(code="x", kind=diag_kind),  # type: ignore[arg-type]
                DiagnosisRecord(code="note", kind="info"),
            ],
        )
    )
    return run


def test_override_is_refused_for_test_and_code_diagnoses(home):
    tree = ResultsTree(home.results)
    _write(tree, "test")
    with pytest.raises(OverrideRefused) as e:
        apply_override(tree, None, "r_01OVERRIDE", by="me", reason="flaky")
    assert e.value.reasons == ["smoke:hw: x is a test diagnosis"]
    _write(tree, "code")
    assert refusals(tree, tree.read_run("r_01OVERRIDE")) == ["smoke:hw: x is a code diagnosis"]
    _write(tree, "station")
    with pytest.raises(OverrideRefused, match="reason"):
        apply_override(tree, None, "r_01OVERRIDE", by="me", reason="  ")
    run = apply_override(tree, None, "r_01OVERRIDE", by="me", reason="hub")
    assert run.override and run.override["by"] == "me"

    from hillab.records.models import GateRecord

    _write(tree, "station", gates=[GateRecord(id="rom", result="failed", kind="measurement")])
    assert "measures the build" in refusals(tree, tree.read_run("r_01OVERRIDE"))[0]


def test_override_and_triage_cli_offline(home):
    tree = ResultsTree(home.results)
    _write(tree, "test")
    cli_runner = CliRunner()
    args = ["--home", str(home.root)]
    r = cli_runner.invoke(cli, ["override", "r_01OVERRIDE", "-r", "lab", *args])
    assert r.exit_code == 1 and "x is a test diagnosis" in r.output
    _write(tree, "station")
    r = cli_runner.invoke(cli, ["override", "r_01OVERRIDE", "-r", "hub reset", *args])
    assert r.exit_code == 0, r.output
    assert "now publishes as success" in r.output
    assert cli_runner.invoke(cli, ["override", "r_nope", "-r", "x", *args]).exit_code == 2

    r = cli_runner.invoke(cli, ["triage", "link", "console_silent", "javascript:alert(1)", *args])
    assert r.exit_code == 2
    r = cli_runner.invoke(
        cli, ["triage", "link", "console_silent", "https://issues/7", "-n", "hub resets", *args]
    )
    assert r.exit_code == 0
    assert "https://issues/7" in cli_runner.invoke(cli, ["triage", "list", *args]).output
    assert cli_runner.invoke(cli, ["triage", "unlink", "console_silent", *args]).exit_code == 0
    assert cli_runner.invoke(cli, ["triage", "unlink", "console_silent", *args]).exit_code == 1


@pytest.mark.plugin("publish")
def test_publish_errors_never_change_the_outcome(project, home, fake_lab):
    http = Replay()  # every forge call 404s
    engine = Engine(home, config(), inventory=fake_lab)
    engine.publish_http = http
    errors: list[str] = []
    engine.listener = lambda k, d: errors.append(d["error"]) if k == "error" else None
    p = engine.prepare(RunRequest(plan_root=project, repo=REPO, ref="main", commit=SHA))
    assert engine.execute(p).outcome == "passed"
    assert errors and all(e.startswith("publish: ") for e in errors)
    assert any("HTTP 404" in e for e in errors)


def test_local_runs_publish_nothing(project, home, fake_lab):
    http = forge_http()
    engine = Engine(home, config(), inventory=fake_lab)
    engine.publish_http = http
    engine.execute(engine.prepare(RunRequest(plan_root=project, filters=Filters(kinds=["host"]))))
    assert http.calls == []


@pytest.mark.plugin("publish")
def test_quarantine_goes_to_chat(project, home, fake_lab):
    FakeBoard("nrf-a").update(console_silent=True)  # its canaries fail
    cfg = config()
    cfg.notify = [NotifyConfig(kind="matrix", url="env:SLACK_URL_TEST", events=["quarantined"])]
    http = forge_http()
    run(project, home, fake_lab, http, cfg, filters=Filters(kinds=["hardware"]), station="nrf-a")
    [msg] = http.sent("POST", "slack")
    assert "station <b>fake-bench/nrf-a</b> quarantined" in msg.body["html"]
    assert "hillab lab requalify fake-bench/nrf-a" in msg.body["text"]


def test_rooms_get_the_run_and_station_events_they_list(home):
    """A room listening for every run gets one message per run (main_fixed over run_passed);
    the default room still hears nothing of a pass. Station events go only where listed."""
    from hillab.integrations.publish import Publisher

    cfg = Config(
        repos=[RepoConfig(url=REPO)],
        notify=[
            NotifyConfig(url="env:SLACK_URL_TEST"),
            NotifyConfig(
                kind="matrix",
                url="https://matrix.example/hook",
                events=["main_fixed", "run_passed", "run_incomplete", "suspect", "drained"],
            ),
        ],
    )
    http = Replay().on("POST", r"hooks\.slack\.com", 200, "ok").on("POST", "matrix", 200, "ok")
    pub = Publisher(home, cfg, http)
    run = RunRecord(
        run_id="r_01PASS",
        project="fw",
        repo=REPO,
        commit=SHA,
        ref="main",
        event="push",
        outcome="passed",
    )
    pub.finished(run, previous_outcome="failed")
    pub.finished(run, previous_outcome="passed")
    pub.finished(run.model_copy(update={"outcome": "incomplete"}))
    pub.station("lab/nrf-a", "suspect", "its agent is unreachable")
    pub.station("lab/nrf-a", "drained", "")
    pub.station("lab/nrf-a", "quarantined", "power_failed")
    assert not pub.errors, pub.errors
    to_slack = [c.body["text"] for c in http.sent("POST", "slack")]
    to_matrix = [c.body["text"] for c in http.sent("POST", "matrix")]
    assert len(to_slack) == 2  # the quarantine and the pass after a failure
    assert "passes again" in to_slack[0] and "quarantined: power_failed" in to_slack[1]
    assert len(to_matrix) == 5
    assert "passes again" in to_matrix[0] and "passed (run" in to_matrix[1]
    assert "incomplete" in to_matrix[2]
    assert to_matrix[3].startswith("station **lab/nrf-a** suspect: its agent is unreachable.")
    assert to_matrix[4] == (
        "station **lab/nrf-a** drained. It takes no jobs until `hillab lab undrain lab/nrf-a`."
    )


def test_an_unreachable_forge_is_tried_once_per_publish(home):
    from hillab.integrations.publish import Publisher

    calls = []

    def down(method, url, headers, body):
        calls.append(url)
        raise TimeoutError("timed out")

    run = RunRecord(
        run_id="r_01DOWN",
        project="fw",
        repo=REPO,
        commit=SHA,
        ref="main",
        event="push",
        outcome="passed",
    )
    pub = Publisher(home, config(), down)
    pub.finished(run)
    assert len(calls) == 1 and len(pub.errors) == 1 and "timed out" in pub.errors[0]


def test_partial_runs_publish_nothing_and_cannot_be_overridden(project, home, fake_lab):
    """A run of some jobs only (filters, repro) says nothing about the commit."""
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "    timeout: 30s\n",
            "    timeout: 30s\n    limits:\n      boot_to_ready: { max: 0s }\n",
            1,
        )
    )
    http = forge_http()
    record = run(project, home, fake_lab, http, filters=Filters(kinds=["hardware"]))
    assert record.partial and record.outcome == "failed"
    assert http.calls == []  # no statuses, no PR comment, no chat
    assert "only some jobs" in refusals(ResultsTree(home.results), record)[0]
