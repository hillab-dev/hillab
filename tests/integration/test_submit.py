"""``jigworks submit`` against a coordinator over TCP with a token (decision 0016, section 7)."""

from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from jigworks.api import submit_routes
from jigworks.api.app import create_app
from jigworks.api.tokens import TokenStore
from jigworks.cli import app as cli
from jigworks.home import ApiConfig, Config, RepoConfig
from jigworks.records.writer import ResultsTree
from jigworks.sched.daemon import Daemon

GIT = ["-c", "user.email=t@example.com", "-c", "user.name=t"]


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *GIT, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def repo(project: Path) -> Path:
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "one")
    return project


@pytest.fixture
def coordinator(home, fake_lab, repo, monkeypatch):
    """A daemon listening on TCP, the repo configured; yields its URL."""
    for k in ("GITHUB_REPOSITORY", "GITHUB_SERVER_URL", "GITHUB_REF", "GITHUB_SHA"):
        monkeypatch.delenv(k, raising=False)
    port = free_port()
    cfg = Config(repos=[RepoConfig(url=str(repo))], api=ApiConfig(listen=f"127.0.0.1:{port}"))
    d = Daemon(home, cfg, fake_lab, poll=False)
    d.start()
    yield d
    d.stop()


@pytest.fixture
def token(home, monkeypatch):
    _, secret = TokenStore(home.tokens).create("ci", ["submit", "read"])
    monkeypatch.setenv("JIGWORKS_TOKEN", secret)
    return secret


def submit(url: str, *args: str):
    return CliRunner().invoke(cli, ["submit", "--url", url, *args])


def url_of(d: Daemon) -> str:
    return f"http://{d.config.api.listen}"


def test_a_passing_run_exits_0_and_names_the_run(coordinator, token, repo, home):
    r = submit(url_of(coordinator), "--repo", str(repo), "--only", "host")
    assert r.exit_code == 0, r.output
    first = r.output.splitlines()[0]
    assert first.startswith("submitted run ") and f"{url_of(coordinator)}/runs/" in first
    assert "PASS test:unit" in r.output  # progress streamed from the run's events
    run = ResultsTree(home.results).read_run(first.split()[2].rstrip(":"))
    event, trigger = submit_routes.submit_event()
    assert (run.outcome, run.event, run.trigger) == ("passed", event, trigger)
    assert run.requested_by == "ci" and run.commit == git(repo, "rev-parse", "HEAD")


def test_a_failing_run_exits_1(coordinator, token, repo, monkeypatch):
    monkeypatch.setenv("FAKE_UNIT_FAIL", "1")
    r = submit(url_of(coordinator), "--repo", str(repo), "--only", "host")
    assert r.exit_code == 1, r.output
    assert "FAIL test:unit" in r.output


def test_a_broken_run_exits_2(coordinator, token, repo):
    r = submit(url_of(coordinator), "--repo", str(repo), "--commit", "0" * 40)
    assert r.exit_code == 2, r.output


def test_json_envelope(coordinator, token, repo):
    r = submit(url_of(coordinator), "--repo", str(repo), "--only", "host", "--json")
    assert r.exit_code == 0, r.output
    env = json.loads(r.stdout)
    assert env["schema"] == "jigworks.cli.submit/1" and env["ok"] is True
    data = env["data"]
    assert data["outcome"] == "passed" and data["exit_code"] == 0
    assert data["run_url"] == f"{url_of(coordinator)}/runs/{data['run_id']}"
    assert data["run"]["run_id"] == data["run_id"]


def test_no_wait_returns_at_once(coordinator, token, repo):
    coordinator.max_runs = 0  # nothing is dispatched
    r = submit(url_of(coordinator), "--repo", str(repo), "--no-wait", "--json")
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)["data"]
    assert data["run_id"] and "outcome" not in data


def test_timeout_exits_3(coordinator, token, repo):
    coordinator.max_runs = 0  # the run stays queued
    r = submit(url_of(coordinator), "--repo", str(repo), "--timeout", "1s")
    assert r.exit_code == 3, r.output
    assert "timed out" in r.output


def test_an_unreachable_coordinator_exits_3(token, repo):
    r = submit(f"http://127.0.0.1:{free_port()}", "--repo", str(repo))
    assert r.exit_code == 3, r.output
    assert "unreachable" in r.output


def test_missing_credentials_exit_2(coordinator, repo, monkeypatch):
    monkeypatch.delenv("JIGWORKS_TOKEN", raising=False)
    r = submit(url_of(coordinator), "--repo", str(repo))
    assert r.exit_code == 2, r.output
    assert "JIGWORKS_TOKEN" in r.output
    assert coordinator.index.queue(("queued", "running", "done")) == []


def test_a_token_without_submit_scope_is_refused(coordinator, repo, home, monkeypatch):
    _, reader = TokenStore(home.tokens).create("reader", ["read"])
    monkeypatch.setenv("JIGWORKS_TOKEN", reader)
    r = submit(url_of(coordinator), "--repo", str(repo))
    assert r.exit_code == 2, r.output
    assert "403" in r.output and "submit" in r.output
    assert coordinator.index.queue(("queued", "running", "done")) == []


def test_a_token_for_another_project_is_refused(coordinator, repo, home, monkeypatch):
    _, other = TokenStore(home.tokens).create("other", ["submit", "read"], projects=["elsewhere"])
    monkeypatch.setenv("JIGWORKS_TOKEN", other)
    r = submit(url_of(coordinator), "--repo", str(repo))
    assert r.exit_code == 2 and "403" in r.output, r.output
    assert coordinator.index.queue(("queued", "running", "done")) == []


def test_only_the_coordinators_repos(coordinator, token):
    r = submit(url_of(coordinator), "--repo", "https://evil.example/x.git", "--commit", "a" * 40)
    assert r.exit_code == 2 and "403" in r.output, r.output


def test_github_actions_environment_gives_the_defaults(coordinator, token, repo, home, monkeypatch):
    """GITHUB_SERVER_URL/GITHUB_REPOSITORY name the repo; GITHUB_REF and GITHUB_SHA the commit."""
    first = git(repo, "rev-parse", "HEAD")
    (repo / "CHANGE").write_text("two")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "two")
    monkeypatch.setenv("GITHUB_SERVER_URL", str(repo.parent))
    monkeypatch.setenv("GITHUB_REPOSITORY", repo.name)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_SHA", first)  # not the head: the job's own commit
    r = submit(url_of(coordinator), "--only", "host", "--json")
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)["data"]
    assert (data["repo"], data["ref"], data["commit"]) == (str(repo), "refs/heads/main", first)
    run = ResultsTree(home.results).read_run(data["run_id"])
    assert run.commit == first and run.ref == "refs/heads/main"


def test_git_checkout_gives_the_defaults(coordinator, token, repo, home, monkeypatch):
    git(repo, "remote", "add", "origin", str(repo))
    monkeypatch.chdir(repo)
    r = submit(url_of(coordinator), "--only", "host", "--json")
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)["data"]
    assert data["repo"] == str(repo) and data["ref"] == "refs/heads/main"
    assert data["commit"] == git(repo, "rev-parse", "HEAD")


def test_a_submit_never_chooses_trust(coordinator, token, repo, home):
    """The body has no trust field (422), and a commit on no branch is untrusted whatever the
    token: it waits for approval and the command exits 2."""
    api = TestClient(create_app(coordinator, tcp=True))
    for extra in ({"trust": "trusted"}, {"event": "push"}, {"trigger": "approval"}):
        res = api.post(
            "/submit",
            json={"repo": str(repo), **extra},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 422, (extra, res.text)

    git(repo, "checkout", "-q", "-b", "fork")
    (repo / "CHANGE").write_text("evil")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "evil")
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "-D", "fork")
    git(repo, "update-ref", "refs/pull/3/head", sha)

    r = submit(url_of(coordinator), "--repo", str(repo), "--commit", sha, "--json")
    assert r.exit_code == 2, r.output
    data = json.loads(r.stdout)["data"]
    assert data["outcome"] == "awaiting_approval" and data["trust"] == "untrusted"
    assert ResultsTree(home.results).read_run(data["run_id"]).trust == "untrusted"


def test_refs_and_commits_that_look_like_options_are_refused(coordinator, token, repo):
    api = TestClient(create_app(coordinator, tcp=True))
    for body in ({"commit": "--upload-pack=x"}, {"ref": "-x"}, {"ref": "--output=/tmp/x"}):
        res = api.post(
            "/submit",
            json={"repo": str(repo), **body},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 422, (body, res.text)


def test_plan_must_be_the_configured_one(coordinator, token, repo):
    r = submit(url_of(coordinator), "--repo", str(repo), "--plan", "other/jigworks.yaml")
    assert r.exit_code == 2 and "422" in r.output, r.output
    r = submit(
        url_of(coordinator), "--repo", str(repo), "--plan", "./jigworks.yaml", "--only", "host"
    )
    assert r.exit_code == 0, r.output


def test_falls_back_to_post_runs_on_an_older_coordinator(home, fake_lab, repo, monkeypatch):
    """A coordinator without POST /submit: today's POST /runs, event manual."""
    monkeypatch.setattr(submit_routes, "router", lambda *a, **k: APIRouter())
    _, secret = TokenStore(home.tokens).create("ci", ["submit", "read"])
    monkeypatch.setenv("JIGWORKS_TOKEN", secret)
    port = free_port()
    cfg = Config(repos=[RepoConfig(url=str(repo))], api=ApiConfig(listen=f"127.0.0.1:{port}"))
    d = Daemon(home, cfg, fake_lab, poll=False)
    d.start()
    try:
        r = submit(f"http://127.0.0.1:{port}", "--repo", str(repo), "--only", "host", "--json")
        assert r.exit_code == 0, r.output
        data = json.loads(r.stdout)["data"]
        run = ResultsTree(home.results).read_run(data["run_id"])
        assert (run.event, run.trigger, run.outcome) == ("manual", "api", "passed")
    finally:
        d.stop()


def test_submit_is_listed_in_help():
    r = CliRunner().invoke(cli, ["--help"])
    assert "submit" in r.output
    r = CliRunner().invoke(cli, ["submit", "--help"])
    assert r.exit_code == 0 and "--timeout" in r.output
