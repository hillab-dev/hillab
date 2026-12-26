"""Every route goes through the policy (decision 0016, section 4.4).

(a) Each route declares exactly one ``need(action)``, apart from a named public list.
(b) A person holding every action, but only in another project and lab, gets 403 or 404 from
    each route that names a run, job, station or lease.
(c) Only ``auth/policy.py`` uses the token checks of ``api/tokens.py``, and only it calls its
    own low-level checks (``may_project``, ``may_lab``, ``allows``): routes use ``policy.may``,
    ``policy.check`` or ``policy.visible``.

The routes walked are the app's effective ones: those each M4 stream's router adds through
``include_router`` too, with login configured so ``/auth/*`` exist.
"""

from __future__ import annotations

import ast
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute, iter_route_contexts
from fastapi.testclient import TestClient

from hillab.api.app import create_app
from hillab.home import (
    ApiConfig,
    AuthConfig,
    Config,
    HealthConfig,
    LabConfig,
    ProviderConfig,
    RepoConfig,
)
from hillab.plan.compile import Filters
from hillab.principal import Principal
from hillab.records.index import Index
from hillab.sched.daemon import Daemon
from hillab.sched.engine import Engine, RunRequest
from hillab.service.auth import roles
from hillab.service.auth.access import AccessData
from tests.helpers.access import given
from tests.helpers.ports import free_port
from tests.integration.test_labs import two_labs  # noqa: F401  (a fixture)

SRC = Path(__file__).resolve().parents[2] / "src" / "hillab"

# Routes without need(), and why
PUBLIC = {
    "/hooks": "a forge webhook: checked by the repo's shared secret",
    "/agents/{name}/tunnel": "an agent's tunnel: token-only, checked by authorize_tunnel",
    "/attempts/{attempt}/stations/": "the station proxy: an attempt's own token (decision 0015)",
    "/leases/{attempt}/stations/": "the station proxy: a lease's own token (decision 0022)",
    # login and logout: before there is anyone to check (stream B); each by its exact path
    "/auth/login": "starts a login",
    "/auth/callback/{provider_name}": "the provider's redirect back",
    "/auth/logout": "ends the caller's own session",
    "/auth/session": "who the caller is",
    "/": "the landing page after a login: who the caller is, as /auth/session",
    "/auth/device": "a CLI's device login, and its approval page",
    "/auth/device/token": "the CLI's poll for its session",
    "/auth/invite": "an invitation's page, and what it gives: whoever holds the link's secret",
    "/auth/invite/login": "starts the login that accepts an invitation: the same secret",
    "/auth/invite/accept": "accepts one as the caller's own session: the secret, and its CSRF value",
    "/auth/static/": "the login pages' styles, fonts and logo: the same for everyone, no data",
    # health (decision 0017, section 3.6): probes carry no token; codes only
    "/healthz": "liveness for a load balancer, container runtime or systemd",
    # the dashboard (decision 0023): frames and files with no data; the data is the API's
    "/ui": "the dashboard's lab page",
    "/ui/": "the dashboard's other pages and its files",
    "/readyz": "readiness for the same",
}


def public(path: str) -> bool:
    # a trailing "/" covers the paths under it; "/" itself only the landing page
    return any(path == p or (p != "/" and p.endswith("/") and path.startswith(p)) for p in PUBLIC)


def effective_routes(app: Any) -> list[Any]:
    """Every route the app serves, those of included routers too (FastAPI keeps those behind
    an ``_IncludedRouter``), each with its effective path and dependencies."""
    out = []
    for rc in iter_route_contexts(app.routes):
        if isinstance(rc.original_route, APIRoute | APIWebSocketRoute):
            out.append(rc)
    return out


def needs(route: Any) -> list[str]:
    out: list[str] = []
    deps = list(route.dependant.dependencies)
    while deps:
        d = deps.pop()
        if getattr(d.call, "action", None):
            out.append(d.call.action)
        deps.extend(d.dependencies)
    return out


def stub_app():
    stub: Any = SimpleNamespace(
        home=SimpleNamespace(tokens=Path("/nonexistent/tokens.json")), config=config()
    )
    return create_app(stub, tcp=True)


# ------------------------------------------------------------------ (a)
@pytest.mark.plugin("audit")
def test_every_route_declares_exactly_one_need():
    app = stub_app()
    seen: set[str] = set()
    for route in effective_routes(app):
        seen.add(route.path)
        got = needs(route)
        if public(route.path):
            assert got == [], f"{route.path} is public but declares {got}"
            continue
        assert len(got) == 1, f"{route.path} declares {got or 'no'} need(): exactly one, please"
    assert len(seen) > 20
    # the included routers' routes are walked: each M4 stream's, login's too
    for path in (
        "/submit",
        "/audit",
        "/secrets/{project}/{name}",
        "/auth/sessions",
        "/auth/people",
        "/access",
        "/access/preview",
        "/access/grants",
        "/access/grants/{grant_id}",
        "/access/people/{person}/suspend",
        "/access/people/{person}/restore",
        "/store",
        "/tokens",
        "/tokens/{token_id}",
        "/auth/tokens",
        "/auth/tokens/{token_id}",
        *PUBLIC,
    ):
        if path.endswith("/"):
            assert any(p.startswith(path) for p in seen), path
        else:
            assert path in seen, f"{path} isn't among the routes walked"


@pytest.mark.plugin("audit")
def test_included_routes_name_their_scope_in_the_openapi_document():
    doc = stub_app().openapi()
    for path, method, action in (
        ("/submit", "post", "submit"),
        ("/audit", "get", "audit.read"),
        ("/secrets/{project}/{name}", "delete", "secrets.manage"),
        ("/auth/sessions", "get", "sessions.manage"),
        ("/auth/people", "get", "sessions.manage"),
        ("/access", "get", "access.project"),
        ("/access/grants/{grant_id}", "delete", "access.project"),
        ("/access/people/{person}/suspend", "post", "access.manage"),
        ("/auth/tokens", "post", "tokens.own"),
        ("/store", "get", "store.read"),
        ("/tokens", "get", "tokens.manage"),
        ("/tokens", "post", "tokens.manage"),
        ("/tokens/{token_id}", "delete", "tokens.manage"),
    ):
        op = doc["paths"][path][method]
        assert op.get("x-hillab-action") == action, (path, op.get("x-hillab-action"))
        assert op.get("x-hillab-scope"), path


# ------------------------------------------------------------------ (c)
CHECKS = {"allows", "may_lab", "may_project"}


@pytest.mark.parametrize("folder", ["api", "sched"])
def test_only_the_policy_uses_the_token_checks(folder):
    for path in sorted((SRC / folder).rglob("*.py")):
        if path == SRC / "api" / "tokens.py":
            continue
        text = path.read_text()
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("api.tokens"):
                bad = CHECKS & {a.name for a in node.names}
                assert not bad, f"{path.relative_to(SRC)} imports {bad} from api/tokens.py"
        assert not re.search(r"\btokens\.(allows|may_lab|may_project)\b", text), path


def test_only_the_policy_calls_its_low_level_checks():
    """Routes and the daemon ask ``policy.may``/``check``/``visible`` (which know people's
    roles); ``may_project``, ``may_lab`` and ``allows`` are the token checks inside them."""
    bad: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        if path == SRC / "auth" / "policy.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Attribute)
                and node.attr in CHECKS
                and isinstance(node.value, ast.Name)
                and node.value.id == "policy"
            ):
                bad.append(f"{path.relative_to(SRC)}:{node.lineno} policy.{node.attr}")
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("auth.policy"):
                for a in node.names:
                    if a.name in CHECKS:
                        bad.append(f"{path.relative_to(SRC)}:{node.lineno} imports {a.name}")
    assert not bad, "use policy.may, policy.check or policy.visible: " + ", ".join(bad)


# ------------------------------------------------------------------ (b)
REPO = "https://example.com/acme/demo.git"
OTHER = "https://example.com/acme/other.git"
HW = Filters(kinds=["hardware"], tests=["smoke"])


def config() -> Config:
    return Config(
        health=HealthConfig(canary_idle=None),
        api=ApiConfig(listen=f"127.0.0.1:{free_port()}"),  # login needs the TCP listener
        auth=AuthConfig(
            public_url="https://hl.example",
            admins=["github:root"],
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
            RepoConfig(
                url=REPO,
                webhook_secret="env:HL_TEST_UNSET",  # the forge plug-in's /hooks is mounted
            ),
            RepoConfig(url=OTHER),
        ],
        labs=[
            LabConfig(id="fake-bench", projects=["demo"]),
            LabConfig(id="other-bench", projects=["other"]),
        ],
    )


ACCESS = given(
    {
        "demo": {"maintainer": ["github:demo-max"]},
        "other": {"maintainer": ["github:outsider"]},
    },
    labs={"fake-bench": ["github:demo-lab"], "other-bench": ["github:outsider"]},
)


def person(login: str, cfg: Config, access: AccessData = ACCESS) -> Principal:
    p = Principal(
        kind="person",
        id=f"github:id/{login}",
        name=f"github:{login}",
        provider="github",
        login=login,
        subject=f"{login}-id",
        authenticated_at=datetime.now(UTC),  # a fresh login: sensitive actions need one
    )
    return roles.grants(p, cfg, access=access)


class Sessions:
    """Stands in for stream B's session store: every ``hlsess_`` bearer is ``who``."""

    def __init__(self, who: Principal):
        self.who = who
        self.daemon: Any = None  # set where a real token is used

    def resolve(self, request: Any, bearer: str | None) -> Principal | None:
        return self.who

    def check_csrf(
        self, request: Any, principal: Principal, *, via_bearer: bool | None = None
    ) -> str | None:
        return None

    def again(self, principal: Principal, access: AccessData) -> Principal:
        """Who they are by the time a change is written: the same."""
        return self.who


@pytest.fixture
def world(project, home, two_labs):  # noqa: F811
    cfg = config()
    engine = Engine(home, cfg, inventory=two_labs, index=Index(home.index_location))
    rec = engine.execute(
        engine.prepare(
            RunRequest(plan_root=project, repo=REPO, station="fake-bench/nrf-a", filters=HW)
        )
    )
    assert rec.outcome == "passed", [(j.key, j.status, j.reason) for j in rec.jobs]
    d = Daemon(home, cfg, two_labs, poll=False)
    d.start()
    lease = d.lease_start("fake-bench/nrf-a", by="root", seconds=600)["lease_id"]
    hw = next(j for j in rec.jobs if j.kind == "test")
    try:
        yield SimpleNamespace(d=d, cfg=cfg, run=rec, job=hw, lease=lease)
    finally:
        d.stop()


# Each route with a run, job, station or lease in its path: how to call it
CASES: dict[str, tuple[str, dict[str, Any] | None]] = {
    "/runs/{run_id}": ("GET", None),
    "/runs/{run_id}/jobs": ("GET", None),
    "/runs/{run_id}/events": ("GET", None),
    "/runs/{run_id}/export/{fmt}": ("GET", None),
    "/runs/{run_id}/override": ("POST", {"reason": "lab trouble"}),
    "/runs/{run_id}/cancel": ("POST", None),
    "/jobs/{job_id}": ("GET", None),
    "/jobs/{job_id}/record": ("GET", None),
    "/jobs/{job_id}/explain": ("GET", None),
    "/jobs/{job_id}/attachments": ("GET", None),
    "/jobs/{job_id}/attachments/{name}": ("GET", None),
    "/jobs/{job_id}/artifact": ("GET", None),
    "/jobs/{job_id}/artifact/{name}": ("GET", None),
    "/jobs/{job_id}/repro": ("POST", {}),
    "/stations/{station_id}/events": ("GET", None),
    "/tests/{test_id}/history": ("GET", None),
    "/stations/{station_id}/requalify": ("POST", None),
    "/stations/{station_id}/drain": ("POST", {"reason": "x"}),
    "/stations/{station_id}/undrain": ("POST", {}),
    "/stations/{station_id}/forget": ("POST", {}),
    "/leases/{lease_id}/heartbeat": ("POST", None),
    "/leases/{lease_id}/end": ("POST", None),
    "/secrets/{project}/{name}": ("PUT", {"value": "v", "refs": ["refs/heads/main"]}),
    "/auth/sessions/{session_id}": ("DELETE", None),
    "/tokens/{token_id}": ("DELETE", None),
    "/auth/tokens/{token_id}": ("DELETE", None),
    "/access/invites/{invite_id}": ("DELETE", None),
    "/access/grants/{grant_id}": ("DELETE", None),
    "/access/people/{person}/suspend": ("POST", {}),
    "/access/people/{person}/restore": ("POST", None),
}
# a route may serve several methods on one path: each is called
EXTRA: dict[str, list[tuple[str, dict[str, Any] | None]]] = {
    "/secrets/{project}/{name}": [("DELETE", None)],
}
PARAMS = (
    "{run_id}",
    "{job_id}",
    "{station_id}",
    "{lease_id}",
    "{project}",
    "{session_id}",
    "{token_id}",
    "{test_id}",
    "{invite_id}",
    "{grant_id}",
    "{person}",
)
# Routes that take a project in the body (or the query) and no path parameter: how to call
# each for the project "demo" the person has no role in.
BODY_CASES: dict[str, tuple[str, dict[str, Any] | None]] = {
    "/runs": ("POST", {"repo": REPO, "ref": "main"}),
    "/submit": ("POST", {"repo": REPO, "ref": "main"}),
    "/imports/junit": (
        "POST",
        {
            "plan": "demo",
            "repo": REPO,
            "target": "nrf",
            "suites": [{"name": "s", "cases": [{"name": "c", "status": "passed"}]}],
        },
    ),
}


@pytest.mark.plugin("audit")
def test_routes_refuse_a_person_whose_rights_are_elsewhere(world):
    out = person("outsider", world.cfg)
    # every action, but in project "other" and lab "other-bench" only
    assert set(out.roles) == {"maintainer:other", "lab-admin:other-bench"}
    world.d.sessions = Sessions(out)
    client = TestClient(create_app(world.d, tcp=True))
    h = {"Authorization": "Bearer hlsess_x"}
    values = {
        "run_id": world.run.run_id,
        "job_id": world.job.job_id,
        "station_id": "fake-bench~nrf-a",
        "lease_id": world.lease,
        "name": "console.log",
        "project": "demo",
        "session_id": "s_1",
        "token_id": "t_1",
        "invite_id": "i_1",
        "grant_id": "grant_1",
        "person": "github:id~1",
        "test_id": "smoke",
        "fmt": "junit",
    }
    checked: set[tuple[str, str]] = set()
    for route in effective_routes(client.app):
        if not isinstance(route.original_route, APIRoute):
            continue
        if not any(p in route.path for p in PARAMS) or public(route.path):
            continue  # no person gets past their own checks
        path = route.path.replace(":path}", "}")
        assert path in CASES, f"add a case for {path} to CASES in {__file__}"
        method = next(iter(route.methods))
        cases = [CASES[path], *EXTRA.get(path, [])]
        found = [c for c in cases if c[0] == method]
        assert found, f"add a {method} case for {path} to EXTRA in {__file__}"
        url = re.sub(r"\{(\w+)(?::path)?\}", lambda m: values[m[1]], route.path)
        for m, body in found:
            r = client.request(m, url, json=body, headers=h)
            assert r.status_code in (403, 404), (m, path, r.status_code, r.text)
            checked.add((m, path))
    assert checked == {(m, p) for p, cs in CASES.items() for m, _ in [cs, *EXTRA.get(p, [])]}

    # routes that take the project in the body: refused for "demo" too, nothing started
    for path, (method, body) in BODY_CASES.items():
        r = client.request(method, path, json=body, headers=h)
        assert r.status_code == 403, (path, r.status_code, r.text)
    # tokens are the admins'
    assert client.get("/tokens", headers=h).status_code == 403
    r = client.post("/tokens", json={"name": "x", "scopes": ["read"]}, headers=h)
    assert r.status_code == 403
    # and the audit log shows none of "demo"'s events (asked for by name)
    got = client.get("/audit", params={"project": "demo"}, headers=h)
    assert got.status_code in (200, 403), got.text
    if got.status_code == 200:
        assert got.json()["events"] == [], got.text

    # the same routes work for the project's maintainer and the lab's admin (the case is live)
    world.d.sessions = Sessions(person("demo-max", world.cfg))
    assert client.get(f"/runs/{world.run.run_id}", headers=h).status_code == 200
    assert client.get(f"/jobs/{world.job.job_id}", headers=h).status_code == 200
    for path, (method, body) in BODY_CASES.items():
        r = client.request(method, path, json=body, headers=h)
        assert r.status_code == 201, (path, r.status_code, r.text)
    world.d.sessions = Sessions(person("demo-lab", world.cfg))
    r = client.post("/stations/fake-bench~nrf-a/drain", json={"reason": "x"}, headers=h)
    assert r.status_code == 200, r.text
    assert client.post(f"/leases/{world.lease}/heartbeat", headers=h).status_code == 200


@pytest.mark.plugin("auth")
def test_a_person_sees_only_what_its_roles_allow(world):
    client = TestClient(create_app(world.d, tcp=True))
    h = {"Authorization": "Bearer hlsess_x"}
    world.d.sessions = Sessions(person("outsider", world.cfg))
    assert client.get("/runs", headers=h).json() == []
    assert [s["id"] for s in client.get("/stations", headers=h).json()] == ["other-bench/nrf-b"]
    assert client.get("/leases", headers=h).json() == []
    st = client.get("/status", headers=h).json()
    assert list(st["stations"]) == ["other-bench/nrf-b"] and st["leases"] == []
    # a person with no role: nothing at all, reads included
    world.d.sessions = Sessions(person("stranger", world.cfg))
    assert client.get("/runs", headers=h).status_code == 403
    assert client.get("/stations", headers=h).status_code == 403
    # the lab's admin: its stations, and of the run only the job on them
    world.d.sessions = Sessions(person("demo-lab", world.cfg))
    assert [s["id"] for s in client.get("/stations", headers=h).json()] == ["fake-bench/nrf-a"]
    run = client.get(f"/runs/{world.run.run_id}", headers=h).json()
    assert [j["job_id"] for j in run["jobs"]] == [world.job.job_id]
    # but not an export: it is the whole run's
    assert client.get(f"/runs/{world.run.run_id}/export/junit", headers=h).status_code == 404
    # the maintainer: the whole run, and may submit
    world.d.sessions = Sessions(person("demo-max", world.cfg))
    assert len(client.get(f"/runs/{world.run.run_id}", headers=h).json()["jobs"]) == 2
    assert client.get(f"/runs/{world.run.run_id}/export/junit", headers=h).status_code == 200
    # an admin: as the socket
    world.d.sessions = Sessions(person("root", world.cfg))
    assert len(client.get("/stations", headers=h).json()) == 2


@pytest.mark.plugin("auth")
def test_a_developer_leases_only_in_labs_that_allow_its_project(world):
    world.d.lease_end(world.lease)
    client = TestClient(create_app(world.d, tcp=True))
    h = {"Authorization": "Bearer hlsess_x"}
    access = given({"demo": {"developer": ["github:dev"]}})
    world.d.sessions = Sessions(person("dev", world.cfg, access))
    r = client.post("/leases", json={"selector": "other-bench/nrf-b", "seconds": 60}, headers=h)
    assert r.status_code == 409 and "fake-bench" in r.json()["error"], r.text
    r = client.post("/leases", json={"selector": "board=nrf52840dk", "seconds": 60}, headers=h)
    assert r.status_code == 201 and r.json()["station"] == "fake-bench/nrf-a", r.text
    # but it may not drain the lab's stations
    r = client.post("/stations/fake-bench~nrf-a/drain", json={"reason": "x"}, headers=h)
    assert r.status_code == 403


# Write routes a developer of the project may call (its own actions): rerun and lease
# Routes about the caller's own things only: anything else isn't there (404)
OWN = {("DELETE", "/auth/tokens/{token_id}")}
DEVELOPER_MAY = {("POST", "/jobs/{job_id}/repro"), ("POST", "/leases/{lease_id}/heartbeat")}
DEVELOPER_MAY |= {("POST", "/leases/{lease_id}/end")}
DEVELOPER_MAY |= {("POST", "/runs/{run_id}/cancel")}  # as submitting it (decision 0023)


@pytest.mark.plugin("audit")
@pytest.mark.parametrize("role", ["viewer", "developer"])
def test_write_routes_refuse_a_low_role_here_with_high_roles_elsewhere(world, home, role):
    """A viewer (or developer) of "demo" who is maintainer of "other" and lab-admin of
    "other-bench" passes every route's coarse need(): each write route's own check, with the
    route's action in "demo" or its lab, must refuse (403). And the refusals of required
    actions are in the audit log."""
    import json

    from hillab.service.audit.chain import files

    access = given(
        {"demo": {role: ["github:low"]}, "other": {"maintainer": ["github:low"]}},
        labs={"fake-bench": ["github:demo-lab"], "other-bench": ["github:low"]},
    )
    low = person("low", world.cfg, access)
    assert set(low.roles) == {f"{role}:demo", "maintainer:other", "lab-admin:other-bench"}
    world.d.sessions = Sessions(low)
    client = TestClient(create_app(world.d, tcp=True))
    h = {"Authorization": "Bearer hlsess_x"}
    values = {
        "run_id": world.run.run_id,
        "job_id": world.job.job_id,
        "station_id": "fake-bench~nrf-a",
        "lease_id": world.lease,
        "name": "API_KEY",  # a secret's (the attachment route is a read: not called)
        "project": "demo",
        "session_id": "s_1",
        "token_id": "t_1",
        "invite_id": "i_1",
        "grant_id": "grant_1",
        "person": "github:id~1",
    }
    called: list[tuple[str, str]] = []
    for path, cases in sorted(CASES.items()):
        for method, body in [cases, *EXTRA.get(path, [])]:
            if method == "GET" or (role == "developer" and (method, path) in DEVELOPER_MAY):
                continue
            url = re.sub(r"\{(\w+)\}", lambda m: values[m[1]], path)
            r = client.request(method, url, json=body, headers=h)
            want = 404 if (method, path) in OWN else 403
            assert r.status_code == want, (role, method, path, r.status_code, r.text)
            called.append((method, path))
    if role == "viewer":  # submitting is a developer's
        for path, (method, body) in BODY_CASES.items():
            r = client.request(method, path, json=body, headers=h)
            assert r.status_code == 403, (path, r.status_code, r.text)
    assert ("PUT", "/secrets/{project}/{name}") in called
    assert ("POST", "/stations/{station_id}/drain") in called

    events = [json.loads(x) for p in files(home.audit) for x in p.read_text().splitlines()]
    refused = {e["kind"] for e in events if e.get("outcome") == "refused"}
    assert {
        "run.overridden",
        "station.drained",
        "station.returned",
        "secret.set",
        "secret.removed",
        "auth.session_revoked",
        "token.revoked",
        "invite.cancelled",
        "access.removed",
        "access.suspended",
        "access.restored",
    } <= refused, refused


def test_a_full_table_of_pending_logins_drops_the_oldest(monkeypatch):
    """Starting a login needs no credential: a full table must never refuse everyone
    (decision 0027). The oldest pending login goes instead."""
    from types import SimpleNamespace

    from hillab.service.auth import sessions

    monkeypatch.setattr(sessions, "MAX_PENDING", 3)
    table = {k: SimpleNamespace(created=sessions.now() - 10 + i) for i, k in enumerate("abc")}
    sessions.SessionTable._room(table, ttl=3600)
    assert sorted(table) == ["b", "c"]
