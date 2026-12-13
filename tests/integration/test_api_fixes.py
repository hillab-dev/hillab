"""Security fixes to the daemon's routes after the M4 reviews (decision 0016): the caller's
credential in ``need()``, refused station operations in the audit log, and POST /runs'
event, ref and commit over TCP."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from jigworks.api.app import create_app
from jigworks.api.tokens import TokenStore
from jigworks.audit.chain import files
from jigworks.auth.principal import Principal
from jigworks.auth.sessions import COOKIE
from jigworks.home import Config, RepoConfig
from jigworks.sched.daemon import Daemon

REPO = "https://github.com/acme/fw.git"


# ------------------------------------------------------------------ need(): the credential
class CookieSessions:
    """A session store whose cookie is a person; no ``jwsess_`` bearer is valid."""

    def __init__(self, who: Principal):
        self.who = who

    def resolve(self, request: Any, bearer: str | None) -> Principal | None:
        if bearer:
            return None
        return self.who if request.cookies.get(COOKIE) else None

    def check_csrf(
        self, request: Any, principal: Principal, *, via_bearer: bool | None = None
    ) -> str | None:
        return None


def stub(sessions: Any) -> Any:
    return SimpleNamespace(
        home=SimpleNamespace(tokens=Path("/nonexistent/tokens.json")),
        config=Config(repos=[RepoConfig(url=REPO)]),
        sessions=sessions,
        submit=lambda body, principal=None: "run_x",
    )


@pytest.mark.parametrize("header", ["Bearer ", "Bearer", "Bearer    ", "Basic dXNlcjpwdw==", "x"])
def test_an_authorization_header_that_is_no_bearer_is_401_not_the_cookie(header):
    """A present Authorization header must carry a bearer: never fall through to the cookie
    (whose CSRF check a bearer request skips)."""
    admin = Principal(kind="person", id="github:id/root", name="github:root", roles=("admin",))
    client = TestClient(create_app(stub(CookieSessions(admin)), tcp=True))
    cookie = {"Cookie": f"{COOKIE}=abc"}
    body = {"repo": REPO, "ref": "main"}
    assert client.post("/runs", json=body, headers=cookie).status_code == 201  # the cookie alone
    r = client.post("/runs", json=body, headers={**cookie, "Authorization": header})
    assert r.status_code == 401, (header, r.status_code, r.text)


# ------------------------------------------------------------------ refused station operations
@pytest.fixture
def daemon(home, fake_lab):
    d = Daemon(home, Config(repos=[RepoConfig(url=REPO)]), fake_lab, poll=False)
    d.start()
    yield d
    d.stop()


def audit_events(home) -> list[dict]:
    return [json.loads(x) for p in files(home.audit) for x in p.read_text().splitlines()]


def test_refused_station_operations_are_audited_as_refused(daemon, home):
    """A token for another lab may not drain, undrain or requalify: each refusal is recorded
    as the operation's own kind with outcome refused and the reason."""
    _, other = TokenStore(home.tokens).create("other", ["lab"], labs=["elsewhere"])
    api = TestClient(create_app(daemon, tcp=True))
    h = {"Authorization": f"Bearer {other}"}
    for op, body in (("drain", {"reason": "x"}), ("undrain", {}), ("requalify", None)):
        r = api.post(f"/stations/fake-bench~nrf-a/{op}", json=body, headers=h)
        assert r.status_code == 403, (op, r.text)
    refused = [e for e in audit_events(home) if e.get("outcome") == "refused"]
    assert [e["kind"] for e in refused] == [
        "station.drained",
        "station.returned",
        "station.requalified",
    ]
    for e in refused:
        assert e["subject"] == {"kind": "station", "id": "fake-bench/nrf-a"}
        assert "fake-bench" in e["details"]["reason"]
        assert e["actor"]["name"] == "other"


def test_a_refused_drain_stands_when_the_audit_log_is_down(daemon, home, monkeypatch):
    from jigworks import audit

    def down(*a: Any, **k: Any) -> None:
        raise audit.AuditUnavailable("disk full")

    _, other = TokenStore(home.tokens).create("other", ["lab"], labs=["elsewhere"])
    api = TestClient(create_app(daemon, tcp=True))
    monkeypatch.setattr(audit, "emit", down)
    r = api.post(
        "/stations/fake-bench~nrf-a/drain",
        json={"reason": "x"},
        headers={"Authorization": f"Bearer {other}"},
    )
    assert r.status_code == 403, r.text


# ------------------------------------------------------------------ POST /runs over TCP
def capture() -> tuple[Any, list[dict]]:
    calls: list[dict] = []
    d = stub(None)
    d.submit = lambda body, principal=None: calls.append(body) or "run_x"
    return d, calls


def test_post_runs_over_tcp_takes_no_event_but_manual(home):
    d, calls = capture()
    d.home = home
    _, tok = TokenStore(home.tokens).create("ci", ["submit"])
    api = TestClient(create_app(d, tcp=True))
    h = {"Authorization": f"Bearer {tok}"}
    for event in ("push", "tag", "schedule", "pr", "submit"):
        r = api.post("/runs", json={"repo": REPO, "ref": "main", "event": event}, headers=h)
        assert r.status_code == 422 and "manual" in r.text, (event, r.text)
    assert calls == []
    assert api.post("/runs", json={"repo": REPO, "ref": "main"}, headers=h).status_code == 201
    r = api.post("/runs", json={"repo": REPO, "ref": "main", "event": "manual"}, headers=h)
    assert r.status_code == 201
    assert [c["event"] for c in calls] == ["manual", "manual"]
    # the Unix socket keeps the caller's event (git hooks, the scheduler's own runs)
    local = TestClient(create_app(d, tcp=False))
    assert local.post("/runs", json={"repo": REPO, "event": "push"}).status_code == 201
    assert calls[-1]["event"] == "push"


def test_post_runs_validates_ref_and_commit_as_submit_does(home):
    d, calls = capture()
    d.home = home
    _, tok = TokenStore(home.tokens).create("ci", ["submit"])
    h = {"Authorization": f"Bearer {tok}"}
    for tcp in (True, False):
        api = TestClient(create_app(d, tcp=tcp))
        for body in (
            {"commit": "--upload-pack=x"},
            {"commit": "HEAD"},
            {"commit": "refs/pull/1/head"},
            {"ref": "-x"},
            {"ref": "--output=/tmp/x"},
        ):
            r = api.post("/runs", json={"repo": REPO, **body}, headers=h)
            assert r.status_code == 422, (tcp, body, r.text)
    assert calls == []
    api = TestClient(create_app(d, tcp=True))
    ok = {"repo": REPO, "ref": "refs/heads/main", "commit": "0f3c2a9d1b7e"}
    assert api.post("/runs", json=ok, headers=h).status_code == 201
