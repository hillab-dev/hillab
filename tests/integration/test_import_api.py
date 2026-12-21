"""``hillab import junit --url``: a CI matrix's JUnit files into one run on a coordinator,
over ``POST /imports/junit`` with a token."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from hillab.api.tokens import TokenRegistry
from hillab.cli import app as cli
from hillab.home import ApiConfig, Config
from hillab.records.writer import ResultsTree
from hillab.sched.daemon import Daemon
from tests.helpers.ports import free_port

REPO = "https://example.com/acme/fw"
COMMIT = "abcdef1234567890"
OK = '<testsuite name="smoke"><testcase name="boot"/><testcase name="wifi"/></testsuite>'
FAIL = (
    '<testsuite name="smoke"><testcase name="boot"/>'
    '<testcase name="wifi"><failure message="no AP"/></testcase></testsuite>'
)


@pytest.fixture
def coordinator(home, fake_lab, monkeypatch):
    for k in ("GITHUB_REPOSITORY", "GITHUB_SERVER_URL", "GITHUB_REF", "GITHUB_SHA", "GITLAB_CI"):
        monkeypatch.delenv(k, raising=False)
    cfg = Config(api=ApiConfig(listen=f"127.0.0.1:{free_port()}"))
    d = Daemon(home, cfg, fake_lab, poll=False)
    d.start()
    yield d
    d.stop()


def url_of(d: Daemon) -> str:
    return f"http://{d.config.api.listen}"


def use_token(home, monkeypatch, scopes, projects=None) -> str:
    _, secret = TokenRegistry(home.tokens).create("ci", scopes, projects=projects)
    monkeypatch.setenv("HILLAB_TOKEN", secret)
    return secret


def run_import(d: Daemon, tmp_path, text: str | None, *args: str):
    files = []
    if text is not None:
        f = tmp_path / f"r{len(list(tmp_path.glob('r*.xml')))}.xml"
        f.write_text(text)
        files = [str(f)]
    argv = ["import", "junit", *files, "--url", url_of(d), "--plan", "fw", "--repo", REPO]
    return CliRunner().invoke(cli, [*argv, "--commit", COMMIT, "--json", *args])


def test_a_matrix_imports_into_one_run_and_closes_it(coordinator, home, tmp_path, monkeypatch):
    use_token(home, monkeypatch, ["submit"])
    a = run_import(coordinator, tmp_path, OK, "--target", "esp32", "--run-key", "gh-7-1")
    b = run_import(coordinator, tmp_path, FAIL, "--target", "nrf52", "--run-key", "gh-7-1")
    assert a.exit_code == 0 and b.exit_code == 0, (a.output, b.output)
    da, db = (json.loads(r.stdout)["data"] for r in (a, b))
    assert da["run_id"] == db["run_id"] and not db["closed"]
    assert db["run_url"].endswith(f"/runs/{db['run_id']}")
    closed = run_import(coordinator, tmp_path, None, "--run-key", "gh-7-1", "--close")
    assert closed.exit_code == 1, closed.output  # a failure: the run failed
    data = json.loads(closed.stdout)["data"]
    assert data["closed"] and data["outcome"] == "failed"
    run = ResultsTree(home.results).read_run(da["run_id"])
    assert run.trigger == "import" and run.requested_by == "ci"
    assert sorted(j.target for j in run.jobs) == ["esp32", "nrf52"]


def test_without_a_key_the_run_closes_at_once(coordinator, home, tmp_path, monkeypatch):
    use_token(home, monkeypatch, ["submit"])
    r = run_import(coordinator, tmp_path, OK, "--target", "esp32")
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["data"]["outcome"] == "passed"


def test_a_read_token_may_not_import(coordinator, home, tmp_path, monkeypatch):
    use_token(home, monkeypatch, ["read"])
    r = run_import(coordinator, tmp_path, OK, "--target", "esp32")
    assert r.exit_code == 2 and "refused (403)" in r.output


def test_a_token_of_another_project_may_not_import(coordinator, home, tmp_path, monkeypatch):
    use_token(home, monkeypatch, ["submit"], projects=["other"])
    r = run_import(coordinator, tmp_path, OK, "--target", "esp32")
    assert r.exit_code == 2 and "refused (403)" in r.output


def test_no_token_no_import(coordinator):
    from fastapi.testclient import TestClient

    from hillab.api.app import create_app

    client = TestClient(create_app(coordinator, tcp=True))
    r = client.post("/imports/junit", json={"plan": "fw", "repo": REPO})
    assert r.status_code == 401
    secret = TokenRegistry(coordinator.home.tokens).create("ci", ["submit"])[1]
    h = {"Authorization": f"Bearer {secret}"}
    # over TCP the repo is required, and a body that isn't one is refused
    assert client.post("/imports/junit", json={"plan": "fw"}, headers=h).status_code == 422
    bad = {
        "plan": "fw",
        "repo": REPO,
        "suites": [{"name": "s", "files": [{"name": "../x", "data": ""}]}],
    }
    assert client.post("/imports/junit", json=bad, headers=h).status_code == 422


def test_known_issues_mute_a_failure_on_the_coordinator(coordinator, home, tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    use_token(home, monkeypatch, ["submit"])
    expires = (datetime.now(UTC).date() + timedelta(days=30)).isoformat()
    known = tmp_path / "known.yaml"
    known.write_text(
        "known_issues:\n  - test: smoke::wifi\n    issue: FW-42\n    owner: radio\n"
        f"    expires: {expires}\n    target: nrf*\n"
    )
    a = run_import(
        coordinator,
        tmp_path,
        FAIL,
        "--target",
        "nrf52",
        "--run-key",
        "gh-8-1",
        "--known-issues",
        str(known),
    )
    assert a.exit_code == 0, a.output
    assert json.loads(a.stdout)["data"]["jobs"][0]["muted"] == "FW-42"
    closed = run_import(coordinator, tmp_path, None, "--run-key", "gh-8-1", "--close")
    assert closed.exit_code == 0, closed.output
    [gate] = json.loads(closed.stdout)["data"]["gates"]
    assert gate["result"] == "passed" and gate["muted"] == ["test:smoke:ci:nrf52 (FW-42)"]
    run = ResultsTree(home.results).read_run(json.loads(a.stdout)["data"]["run_id"])
    assert run.jobs[0].muted == "FW-42"
