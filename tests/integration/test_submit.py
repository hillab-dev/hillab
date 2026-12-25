"""``hillab submit`` against a coordinator over TCP with a token (decision 0016, section 7)."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hillab.api import submit_routes
from hillab.api.app import create_app
from hillab.api.tokens import TokenRegistry
from hillab.cli import app as cli
from hillab.home import ApiConfig, Config, RepoConfig, SecretConfig
from hillab.records.writer import ResultsTree
from hillab.sched.daemon import Daemon
from hillab.sched.state import SchedState
from tests.helpers.ports import free_port

GIT = ["-c", "user.email=t@example.com", "-c", "user.name=t"]


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *GIT, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(project: Path) -> Path:
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "one")
    return project


@pytest.fixture
def coordinator(home, fake_lab, repo, monkeypatch):
    """A daemon listening on TCP, the repo configured; yields its URL."""
    for k in (
        *("GITHUB_REPOSITORY", "GITHUB_SERVER_URL", "GITHUB_REF", "GITHUB_SHA"),
        *("GITHUB_ACTIONS", "GITHUB_RUN_ID", "GITLAB_CI", "CI_JOB_URL", "HILLAB_CI_URL"),
    ):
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
    monkeypatch.setenv("HILLAB_TOKEN", secret)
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


def test_submit_and_run_give_an_outcome_the_same_exit_code():
    from hillab.cli.run import _exit_code
    from hillab.cli.submit import OUTCOME_EXIT

    for outcome in ("passed", "failed", "error", "incomplete"):
        assert OUTCOME_EXIT[outcome] == _exit_code(outcome), outcome
    assert OUTCOME_EXIT["awaiting_approval"] == 4  # no result yet, as a timeout


def test_a_broken_run_exits_2(coordinator, token, repo):
    r = submit(url_of(coordinator), "--repo", str(repo), "--commit", "0" * 40)
    assert r.exit_code == 2, r.output


def test_json_envelope(coordinator, token, repo):
    r = submit(url_of(coordinator), "--repo", str(repo), "--only", "host", "--json")
    assert r.exit_code == 0, r.output
    env = json.loads(r.stdout)
    assert env["schema"] == "hillab.cli.submit/1" and env["ok"] is True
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


def test_timeout_exits_4(coordinator, token, repo):
    coordinator.max_runs = 0  # the run stays queued
    r = submit(url_of(coordinator), "--repo", str(repo), "--timeout", "1s")
    assert r.exit_code == 4, r.output
    assert "timed out" in r.output


def test_an_unreachable_coordinator_exits_4(token, repo):
    r = submit(f"http://127.0.0.1:{free_port()}", "--repo", str(repo))
    assert r.exit_code == 4, r.output
    assert "unreachable" in r.output


def test_missing_credentials_exit_2(coordinator, repo, monkeypatch):
    monkeypatch.delenv("HILLAB_TOKEN", raising=False)
    r = submit(url_of(coordinator), "--repo", str(repo))
    assert r.exit_code == 2, r.output
    assert "HILLAB_TOKEN" in r.output
    assert SchedState(coordinator.index).queue(("queued", "running", "done")) == []


def test_a_token_without_submit_scope_is_refused(coordinator, repo, home, monkeypatch):
    _, reader = TokenRegistry(home.tokens).create("reader", ["read"])
    monkeypatch.setenv("HILLAB_TOKEN", reader)
    r = submit(url_of(coordinator), "--repo", str(repo))
    assert r.exit_code == 2, r.output
    assert "403" in r.output and "submit" in r.output
    assert SchedState(coordinator.index).queue(("queued", "running", "done")) == []


def test_a_token_for_another_project_is_refused(coordinator, repo, home, monkeypatch):
    _, other = TokenRegistry(home.tokens).create(
        "other", ["submit", "read"], projects=["elsewhere"]
    )
    monkeypatch.setenv("HILLAB_TOKEN", other)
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
    assert r.exit_code == 4, r.output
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
    r = submit(url_of(coordinator), "--repo", str(repo), "--plan", "other/hillab.yaml")
    assert r.exit_code == 2 and "422" in r.output, r.output
    r = submit(
        url_of(coordinator), "--repo", str(repo), "--plan", "./hillab.yaml", "--only", "host"
    )
    assert r.exit_code == 0, r.output


def test_falls_back_to_post_runs_on_an_older_coordinator(home, fake_lab, repo, monkeypatch):
    """A coordinator without POST /submit: today's POST /runs, event manual."""
    monkeypatch.setattr(submit_routes, "router", lambda *a, **k: APIRouter())
    _, secret = TokenRegistry(home.tokens).create("ci", ["submit", "read"])
    monkeypatch.setenv("HILLAB_TOKEN", secret)
    port = free_port()
    cfg = Config(repos=[RepoConfig(url=str(repo))], api=ApiConfig(listen=f"127.0.0.1:{port}"))
    d = Daemon(home, cfg, fake_lab, poll=False)
    d.start()
    monkeypatch.setenv("HILLAB_CI_URL", "https://ci.example.test/job/7")  # POST /runs has none
    try:
        r = submit(f"http://127.0.0.1:{port}", "--repo", str(repo), "--only", "host", "--json")
        assert r.exit_code == 0, r.output
        data = json.loads(r.stdout)["data"]
        run = ResultsTree(home.results).read_run(data["run_id"])
        assert (run.event, run.trigger, run.outcome) == ("manual", "api", "passed")
        assert run.ci_url is None
    finally:
        d.stop()


def test_the_run_links_back_to_the_ci_job(coordinator, token, repo, home, monkeypatch):
    """The CI job's URL goes with the run: on its record, in the index, in --json."""
    from hillab.records.index import Index

    job = "https://github.com/acme/fw/actions/runs/42/attempts/2"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/fw")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    r = submit(url_of(coordinator), "--repo", str(repo), "--only", "host", "--json")
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)["data"]
    assert data["ci_url"] == job
    assert ResultsTree(home.results).read_run(data["run_id"]).ci_url == job
    rows = Index(home.index_location).runs()
    assert [row["ci_url"] for row in rows if row["id"] == data["run_id"]] == [job]


def test_a_ci_url_that_isnt_a_plain_link_is_refused_or_dropped(
    coordinator, token, repo, home, monkeypatch
):
    api = TestClient(create_app(coordinator, tcp=True))
    for bad in (
        "javascript:alert(1)",
        'https://x.test/"><script>alert(1)</script>',
        "https://x.test/a b",
        "ftp://x.test/job",
        "https:///nohost",
    ):
        res = api.post(
            "/submit",
            json={"repo": str(repo), "ci_url": bad},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 422, (bad, res.text)
    # the CLI warns and submits without it
    monkeypatch.setenv("HILLAB_CI_URL", "javascript:alert(1)")
    r = submit(url_of(coordinator), "--repo", str(repo), "--only", "host", "--json")
    assert r.exit_code == 0, r.output
    assert "won't link to its CI job" in r.stderr
    data = json.loads(r.stdout)["data"]
    assert "ci_url" not in data
    assert ResultsTree(home.results).read_run(data["run_id"]).ci_url is None


def test_a_coordinator_that_doesnt_know_ci_url_still_takes_the_run(
    home, fake_lab, repo, monkeypatch
):
    """A coordinator from before runs linked to their CI job refuses the field (422): the CLI
    submits again without it."""
    from pydantic import BaseModel, ConfigDict, Field

    from hillab.api.models import FiltersIn

    class Before(BaseModel):  # SubmitIn as it was
        model_config = ConfigDict(extra="forbid")
        repo: str
        ref: str | None = None
        commit: str | None = None
        plan: str | None = None
        filters: FiltersIn = Field(default_factory=FiltersIn)
        ci_url: None = Field(None, exclude=True)

    monkeypatch.setattr(submit_routes, "SubmitIn", Before)
    _, secret = TokenRegistry(home.tokens).create("ci", ["submit", "read"])
    monkeypatch.setenv("HILLAB_TOKEN", secret)
    monkeypatch.setenv("HILLAB_CI_URL", "https://ci.example.test/job/7")
    port = free_port()
    cfg = Config(repos=[RepoConfig(url=str(repo))], api=ApiConfig(listen=f"127.0.0.1:{port}"))
    d = Daemon(home, cfg, fake_lab, poll=False)
    d.start()
    try:
        r = submit(f"http://127.0.0.1:{port}", "--repo", str(repo), "--only", "host", "--json")
        assert r.exit_code == 0, r.output
        data = json.loads(r.stdout)["data"]
        assert ResultsTree(home.results).read_run(data["run_id"]).ci_url is None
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

    from hillab.home import AuthConfig, ProviderConfig
    from hillab.principal import Principal
    from hillab.service.auth import roles
    from tests.helpers.access import given

    a, b = "https://github.com/acme/a", "https://github.com/acme/b"
    cfg = Config(
        api=ApiConfig(listen="127.0.0.1:8780"),
        auth=AuthConfig(
            public_url="https://hl.example",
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
            RepoConfig(url=a),
            RepoConfig(url=b),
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
        access=given({"a": {"developer": ["github:mallory"]}, "b": {"viewer": ["github:mallory"]}}),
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
    h = {"Authorization": "Bearer hlsess_x"}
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
    from http.server import BaseHTTPRequestHandler

    from tests.helpers.ports import LoopbackHTTPServer

    seen: dict[str, str | None] = {}

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["authorization"] = self.headers.get("Authorization")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": 1}')

        def log_message(self, *a):
            pass

    other = LoopbackHTTPServer(("127.0.0.1", 0), Other)

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{other.server_port}/x")
            self.end_headers()

        def log_message(self, *a):
            pass

    first = LoopbackHTTPServer(("127.0.0.1", 0), Redirect)
    for srv in (first, other):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{first.server_port}", seen
    for srv in (first, other):
        srv.shutdown()
        srv.server_close()


def test_the_submit_cli_never_forwards_its_credential_across_a_redirect(redirecting):
    from hillab.cli.submit import Coordinator

    url, seen = redirecting
    assert Coordinator(url, "hlt_SECRET").call("GET", "/runs/x") == {"ok": 1}
    assert "authorization" in seen  # the redirect was followed ...
    assert seen["authorization"] is None  # ... without the credential


def test_the_daemon_client_never_follows_a_redirect_with_its_credential(redirecting):
    from hillab.sched.client import DaemonClient, DaemonError

    url, seen = redirecting
    with pytest.raises(DaemonError, match="redirected"):
        DaemonClient(None, url=url, token="hlt_SECRET").get("/status")
    assert seen == {}


@pytest.mark.plugin("auth")
def test_a_session_never_goes_over_plain_http_to_another_machine(monkeypatch, capsys):
    from hillab.sched.client import DaemonClient, DaemonError, check_transport

    with pytest.raises(DaemonError, match="https"):
        check_transport("http://ci.example:8780", "hlsess_abc")
    with pytest.raises(DaemonError, match="https"):
        DaemonClient(None, url="http://ci.example:8780", token="hlsess_abc").get("/status")
    # https, or this machine: fine
    for url in (
        "https://ci.example",
        "http://127.0.0.1:8780",
        "http://localhost:1",
        "http://[::1]:2",
    ):
        assert check_transport(url, "hlsess_abc") is None
        assert check_transport(url, "hlt_abc") is None
    # a token over http to another machine: a warning
    warning = check_transport("http://ci.example:8780", "hlt_abc")
    assert warning and "https" in warning

    # hillab submit refuses a session the same way (exit 2), before sending anything
    monkeypatch.delenv("HILLAB_TOKEN", raising=False)
    monkeypatch.setattr("hillab.service.auth.credentials.load", lambda url: "hlsess_abc")
    r = submit("http://ci.example:8780", "--repo", "https://example.com/x.git", "--ref", "main")
    assert r.exit_code == 2 and "https" in r.output, r.output


# ------------------------------------------------------------------ results back: JUnit
def _get(url: str, secret: str) -> tuple[int, bytes, str]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {secret}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Disposition") or ""
    except urllib.error.HTTPError as e:
        return e.code, e.read(), ""


def test_submit_writes_the_runs_junit(coordinator, token, repo, tmp_path, monkeypatch):
    import xml.etree.ElementTree as ET

    monkeypatch.setenv("FAKE_UNIT_FAIL", "1")
    out = tmp_path / "ci" / "hil.xml"
    r = submit(url_of(coordinator), "--repo", str(repo), "--only", "host", "--junit", str(out))
    assert r.exit_code == 1, r.output  # the run's result, file or not
    assert f"junit: {out}" in r.output
    root = ET.parse(out).getroot()
    assert root.tag == "testsuites" and root.find(".//failure") is not None


def test_junit_needs_wait(coordinator, token, repo, tmp_path):
    r = submit(url_of(coordinator), "--repo", str(repo), "--no-wait", "--junit", "x.xml")
    assert r.exit_code == 2 and "--junit needs --wait" in r.output


def test_a_junit_the_coordinator_cant_give_is_a_warning(coordinator, token, repo, monkeypatch):
    """An older coordinator, without the export route: the exit code is still the run's."""
    from hillab.cli import submit as submit_cli

    def gone(self, run_id, fmt, timeout=120):
        raise submit_cli.Refused(404, "Not Found")

    monkeypatch.setattr(submit_cli.Coordinator, "export", gone)
    r = submit(url_of(coordinator), "--repo", str(repo), "--only", "host", "--junit", "x.xml")
    assert r.exit_code == 0, r.output
    assert "warning: no junit file for run" in r.output and "404" in r.output


def test_the_export_route_reads_as_the_run_does(coordinator, token, repo, home, tmp_path):
    r = submit(url_of(coordinator), "--repo", str(repo), "--only", "host", "--json")
    run_id = json.loads(r.stdout)["data"]["run_id"]
    base = f"{url_of(coordinator)}/runs/{run_id}/export"
    status, body, disposition = _get(f"{base}/junit", token)
    assert status == 200 and body.startswith(b"<?xml")
    assert disposition == f'attachment; filename="junit-{run_id}.xml"'
    status, body, _ = _get(f"{base}/sarif", token)
    assert status == 404 and b"no exporter 'sarif' (known: junit)" in body
    status, _, _ = _get(f"{base}/html", token)
    assert status == 404
    _, other = TokenRegistry(home.tokens).create("other", ["read"], projects=["elsewhere"])
    assert _get(f"{base}/junit", other)[0] == 404  # as if the run weren't there
    _, writer = TokenRegistry(home.tokens).create("w", ["submit"])
    assert _get(f"{base}/junit", writer)[0] == 403  # reading needs read
    assert _get(f"{url_of(coordinator)}/runs/r_nope/export/junit", token)[0] == 404

    # hillab report --format junit --url: the same file, from anywhere
    r = CliRunner().invoke(
        cli,
        ["report", "--format", "junit", "--url", url_of(coordinator), "--run", run_id,
         "--out", str(tmp_path)],
    )  # fmt: skip
    assert r.exit_code == 0, r.output
    assert (tmp_path / f"junit-{run_id}.xml").read_bytes() == _get(f"{base}/junit", token)[1]
    r = CliRunner().invoke(cli, ["report", "--format", "junit", "--url", url_of(coordinator)])
    assert r.exit_code == 2 and "--run" in r.output


def test_a_run_not_yet_finished_has_no_export(coordinator, token, repo):
    coordinator.max_runs = 0  # the run stays queued
    r = submit(url_of(coordinator), "--repo", str(repo), "--no-wait", "--json")
    run_id = json.loads(r.stdout)["data"]["run_id"]
    status, body, _ = _get(f"{url_of(coordinator)}/runs/{run_id}/export/junit", token)
    assert status == 409 and b"hasn't finished" in body
