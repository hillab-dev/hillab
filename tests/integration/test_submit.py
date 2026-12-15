"""``jigworks submit`` against a coordinator over TCP with a token (decision 0016, section 7)."""

from __future__ import annotations

import json
import re
import socket
import subprocess
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from jigworks.api import submit_routes
from jigworks.api.app import create_app
from jigworks.api.tokens import TokenRegistry
from jigworks.cli import app as cli
from jigworks.home import ApiConfig, Config, RepoConfig, SecretConfig
from jigworks.records.writer import ResultsTree
from jigworks.sched.daemon import Daemon
from jigworks.sched.state import SchedState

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
    _, secret = TokenRegistry(home.tokens).create("ci", ["submit", "read"])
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
    assert SchedState(coordinator.index).queue(("queued", "running", "done")) == []


def test_a_token_without_submit_scope_is_refused(coordinator, repo, home, monkeypatch):
    _, reader = TokenRegistry(home.tokens).create("reader", ["read"])
    monkeypatch.setenv("JIGWORKS_TOKEN", reader)
    r = submit(url_of(coordinator), "--repo", str(repo))
    assert r.exit_code == 2, r.output
    assert "403" in r.output and "submit" in r.output
    assert SchedState(coordinator.index).queue(("queued", "running", "done")) == []


def test_a_token_for_another_project_is_refused(coordinator, repo, home, monkeypatch):
    _, other = TokenRegistry(home.tokens).create(
        "other", ["submit", "read"], projects=["elsewhere"]
    )
    monkeypatch.setenv("JIGWORKS_TOKEN", other)
    r = submit(url_of(coordinator), "--repo", str(repo))
    assert r.exit_code == 2 and "403" in r.output, r.output
    assert SchedState(coordinator.index).queue(("queued", "running", "done")) == []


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
    _, secret = TokenRegistry(home.tokens).create("ci", ["submit", "read"])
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


def plain_help(*args: str) -> tuple[int, str]:
    """The help text without colour, whatever the terminal (CI forces Rich's colours on)."""
    env = {"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200", "FORCE_COLOR": ""}
    r = CliRunner().invoke(cli, [*args, "--help"], env=env)
    return r.exit_code, re.sub(r"\x1b\[[0-9;]*m", "", r.output)


def test_submit_is_listed_in_help():
    _, out = plain_help()
    assert "submit" in out
    code, out = plain_help("submit")
    assert code == 0 and "--timeout" in out, out


# ------------------------------------------------------------------ review fixes (M4)
def test_post_runs_over_tcp_cannot_choose_push_to_get_a_main_only_secret(
    home, fake_lab, project, tmp_path, monkeypatch
):
    """A submit token may not send event push for a main ref and a feature-branch commit:
    a secret bound to refs/heads/main (push, tag, schedule) would skip its ref check."""
    from tests.integration.test_secrets import ENV_VAR, VALUE, add_probe

    monkeypatch.setenv(ENV_VAR, VALUE)
    out = tmp_path / "probe-out.json"
    monkeypatch.setenv("PROBE_OUT", str(out))
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "base")
    git(project, "checkout", "-q", "-b", "feature")
    add_probe(project, "[SIGNING_KEY]")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "feature asks for the secret")
    feat = git(project, "rev-parse", "HEAD")
    git(project, "checkout", "-q", "main")
    cfg = Config(
        repos=[RepoConfig(url=str(project))],
        secrets=[
            SecretConfig.model_validate(
                {
                    "name": "SIGNING_KEY",
                    "value": f"env:{ENV_VAR}",
                    "projects": ["*"],
                    "refs": ["refs/heads/main"],
                }
            )
        ],
    )
    d = Daemon(home, cfg, fake_lab, poll=False)
    d.start()
    try:
        _, tok = TokenRegistry(home.tokens).create("ci", ["submit", "read"])
        api = TestClient(create_app(d, tcp=True))
        res = api.post(
            "/runs",
            json={
                "repo": str(project),
                "ref": "refs/heads/main",
                "commit": feat,
                "event": "push",
                "filters": {"tests": ["probe"]},
            },
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert res.status_code == 422, res.text
        assert not out.exists()  # no run, no secret
    finally:
        d.stop()


@pytest.mark.plugin("auth")
def test_submit_needs_a_developer_of_the_project_not_a_viewer(tmp_path):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from jigworks.home import AuthConfig, ProviderConfig, RolesConfig
    from jigworks.principal import Principal
    from jigworks.service.auth import roles

    a, b = "https://github.com/acme/a", "https://github.com/acme/b"
    cfg = Config(
        api=ApiConfig(listen="127.0.0.1:8780"),
        auth=AuthConfig(
            public_url="https://jw.example",
            providers=[
                ProviderConfig(
                    name="github",
                    kind="github",
                    client_id="x",
                    allow={"orgs": ["acme"]},  # type: ignore[arg-type]
                )
            ],
        ),
        repos=[
            RepoConfig(url=a, roles=RolesConfig(developer=["github:mallory"])),
            RepoConfig(url=b, roles=RolesConfig(viewer=["github:mallory"])),
        ],
    )
    who = roles.grants(
        Principal(
            kind="person",
            id="github:id/mallory",
            name="github:mallory",
            provider="github",
            login="mallory",
            subject="1",
            authenticated_at=datetime.now(UTC),
        ),
        cfg,
    )
    assert set(who.roles) == {"developer:a", "viewer:b"}

    class Sessions:
        def resolve(self, request, bearer):
            return who

        def check_csrf(self, request, principal, *, via_bearer=None):
            return None

    submitted: list[dict] = []
    d = SimpleNamespace(
        home=SimpleNamespace(tokens=tmp_path / "tokens.json"),
        config=cfg,
        sessions=Sessions(),
        submit=lambda body, principal=None: submitted.append(body) or "run_x",
    )
    api = TestClient(create_app(d, tcp=True))  # type: ignore[arg-type]
    h = {"Authorization": "Bearer jwsess_x"}
    assert api.post("/submit", json={"repo": b, "ref": "main"}, headers=h).status_code == 403
    assert api.post("/runs", json={"repo": b, "ref": "main"}, headers=h).status_code == 403
    assert submitted == []
    assert api.post("/submit", json={"repo": a, "ref": "main"}, headers=h).status_code == 201
    assert [x["repo"] for x in submitted] == [a]


@pytest.fixture
def redirecting():
    """A server that redirects every request to a second one (another origin), which records
    the Authorization header it gets."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen: dict[str, str | None] = {}

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["authorization"] = self.headers.get("Authorization")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": 1}')

        def log_message(self, *a):
            pass

    other = HTTPServer(("127.0.0.1", 0), Other)

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{other.server_port}/x")
            self.end_headers()

        def log_message(self, *a):
            pass

    first = HTTPServer(("127.0.0.1", 0), Redirect)
    for srv in (first, other):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{first.server_port}", seen
    for srv in (first, other):
        srv.shutdown()
        srv.server_close()


def test_the_submit_cli_never_forwards_its_credential_across_a_redirect(redirecting):
    from jigworks.cli.submit import Coordinator

    url, seen = redirecting
    assert Coordinator(url, "jwt_SECRET").call("GET", "/runs/x") == {"ok": 1}
    assert "authorization" in seen  # the redirect was followed ...
    assert seen["authorization"] is None  # ... without the credential


def test_the_daemon_client_never_follows_a_redirect_with_its_credential(redirecting):
    from jigworks.sched.client import DaemonClient, DaemonError

    url, seen = redirecting
    with pytest.raises(DaemonError, match="redirected"):
        DaemonClient(None, url=url, token="jwt_SECRET").get("/status")
    assert seen == {}


@pytest.mark.plugin("auth")
def test_a_session_never_goes_over_plain_http_to_another_machine(monkeypatch, capsys):
    from jigworks.sched.client import DaemonClient, DaemonError, check_transport

    with pytest.raises(DaemonError, match="https"):
        check_transport("http://ci.example:8780", "jwsess_abc")
    with pytest.raises(DaemonError, match="https"):
        DaemonClient(None, url="http://ci.example:8780", token="jwsess_abc").get("/status")
    # https, or this machine: fine
    for url in (
        "https://ci.example",
        "http://127.0.0.1:8780",
        "http://localhost:1",
        "http://[::1]:2",
    ):
        assert check_transport(url, "jwsess_abc") is None
        assert check_transport(url, "jwt_abc") is None
    # a token over http to another machine: a warning
    warning = check_transport("http://ci.example:8780", "jwt_abc")
    assert warning and "https" in warning

    # jigworks submit refuses a session the same way (exit 2), before sending anything
    monkeypatch.delenv("JIGWORKS_TOKEN", raising=False)
    monkeypatch.setattr("jigworks.service.auth.credentials.load", lambda url: "jwsess_abc")
    r = submit("http://ci.example:8780", "--repo", "https://example.com/x.git", "--ref", "main")
    assert r.exit_code == 2 and "https" in r.output, r.output
