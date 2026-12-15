"""Login hardening after the M4 security review (decision 0016, section 3): device approval by
web sessions only, verified emails, CSRF with an empty bearer, https provider URLs, pinned
allow-list names, OIDC login subjects, forge actor ids, and revocation without the audit log."""

from __future__ import annotations

import base64
import json
import time
from types import SimpleNamespace

import pytest

from jigworks.home import (
    AllowConfig,
    AuthConfig,
    Config,
    ProviderConfig,
    RepoConfig,
    RolesConfig,
)
from jigworks.principal import Principal, forge_actor
from jigworks.service.auth import oidc, roles
from jigworks.service.auth.sessions import COOKIE, SessionTable
from tests.unit import test_login as tl
from tests.unit.test_login import (
    approve,
    auth_config,
    browser,
    me,
    poll,
    provider_cfg,
    start_device,
    web_login,
)

# test_login's fixtures, shared
idp = tl.idp
started = tl.started
clock = tl.clock
xdg = tl.xdg


def _jwt(claims: dict) -> str:
    b = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"e30.{b}.sig"


def _cli_session(d, b) -> str:
    """A CLI session approved by browser ``b``."""
    cli = browser(d)
    start = start_device(cli)
    assert approve(b, start["user_code"]).status_code == 200
    got = poll(cli, start)
    assert got.status_code == 200, got.text
    return got.json()["session"]


# ------------------------------------------------------------------ device approval
@pytest.mark.plugin("auth")
def test_only_a_web_session_approves_a_device(started, idp, clock):
    """A CLI session put in the browser's cookie can't approve another CLI (page or POST)."""
    d = started(auth_config(idp))
    b = browser(d)
    web_login(b, idp)
    secret = _cli_session(d, b)
    cookie_cli = browser(d)
    cookie_cli.cookies.set(COOKIE, secret)
    start = start_device(browser(d))
    page = cookie_cli.get("/auth/device", params={"code": start["user_code"]})
    assert page.status_code == 403
    assert "browser login" in page.text
    csrf = me(cookie_cli).json()["csrf"]
    r = approve(cookie_cli, start["user_code"], data={"csrf": csrf})
    assert r.status_code == 403
    assert d.sessions.device_by_user_code(start["user_code"]).status == "pending"


@pytest.mark.plugin("auth")
def test_a_cli_session_never_outlives_or_refreshes_its_approver(started, idp, clock):
    """The CLI session ends by the approver's expiry and keeps the approver's login time."""
    d = started(auth_config(idp))
    b = browser(d)
    web_login(b, idp)
    web = me(b).json()
    for _ in range(11):  # used every hour (never idle), an hour before its 12 h are up
        clock[0] += 3600
        assert me(b).status_code == 200
    secret = _cli_session(d, b)
    cli = me(browser(d), headers={"Authorization": f"Bearer {secret}"}).json()
    assert cli["session_kind"] == "cli"
    assert cli["expires_at"] == web["expires_at"]
    assert cli["authenticated_at"] == web["authenticated_at"]


@pytest.mark.plugin("auth")
def test_a_device_approval_chain_ends_with_the_first_login(started, idp, clock):
    """The review's chain: each CLI session approving the next. It must stop working."""
    d = started(auth_config(idp))
    b = browser(d)
    web_login(b, idp)
    secret = None
    for i in range(4):
        clock[0] += 3600 if i == 0 else 11 * 3600
        cli = browser(d)
        start = start_device(cli)
        if secret is not None:
            b = browser(d)
            b.cookies.set(COOKIE, secret)
        if me(b).status_code != 200 or approve(b, start["user_code"]).status_code != 200:
            break
        got = poll(cli, start)
        if got.status_code != 200:
            break
        secret = got.json()["session"]
    r = browser(d).get("/auth/session", headers={"Authorization": f"Bearer {secret}"})
    assert r.status_code == 401


# ------------------------------------------------------------------ emails
def _oidc_exchange(monkeypatch, cfg: ProviderConfig, **claims) -> oidc.Identity:
    p = oidc.OIDCProvider(cfg)
    p._discovery = {"issuer": "https://i", "authorization_endpoint": "x", "token_endpoint": "t"}
    base = {
        "iss": "https://i",
        "sub": "attacker-sub",
        "aud": "me",
        "exp": time.time() + 60,
        "iat": time.time(),
        "nonce": "n",
    }
    monkeypatch.setattr(oidc, "_http", lambda *a, **k: {"id_token": _jwt({**base, **claims})})
    return p.exchange("c", "r", "v", "n")


def test_an_unverified_email_is_never_a_login_or_allowed(monkeypatch):
    cfg = ProviderConfig(
        name="corp",
        kind="oidc",
        client_id="me",
        issuer="https://i",
        allow=AllowConfig(users=["alice@corp.example"]),
    )
    ident = _oidc_exchange(monkeypatch, cfg, email="alice@corp.example", email_verified=False)
    assert ident.login == "attacker-sub"
    assert not oidc.identity_allowed(ident, cfg)


def test_an_email_in_allow_users_matches_only_a_verified_email(monkeypatch):
    cfg = ProviderConfig(
        name="corp",
        kind="oidc",
        client_id="me",
        issuer="https://i",
        allow=AllowConfig(users=["alice@corp.example"]),
    )
    # an unverified email as preferred_username doesn't match either
    spoof = _oidc_exchange(
        monkeypatch,
        cfg,
        preferred_username="alice@corp.example",
        email="alice@corp.example",
        email_verified=False,
    )
    assert not oidc.identity_allowed(spoof, cfg)
    real = _oidc_exchange(monkeypatch, cfg, email="Alice@corp.example", email_verified=True)
    assert real.login == "Alice@corp.example"
    assert oidc.identity_allowed(real, cfg)


def _errors(cfg: Config) -> list[str]:
    return oidc.validate_config(cfg)


def test_github_allow_users_lists_logins_not_emails(idp):
    p = provider_cfg(idp, "github")
    cfg = auth_config(idp, p)
    cfg.auth.providers[0] = p.model_copy(update={"allow": AllowConfig(users=["a@example.com"])})
    assert any("allow.users" in e for e in _errors(cfg))


# ------------------------------------------------------------------ CSRF and empty bearers
@pytest.mark.plugin("auth")
def test_an_empty_bearer_header_is_401_not_the_cookie(started, idp):
    d = started(auth_config(idp))
    b = browser(d)
    web_login(b, idp)
    assert b.post("/auth/logout", headers={"Authorization": "Bearer "}).status_code == 401
    assert b.post("/auth/logout", headers={"Authorization": "Bearer   "}).status_code == 401
    assert me(b).status_code == 200  # still logged in


def test_check_csrf_exempts_only_a_session_from_a_bearer():
    store = SessionTable(SimpleNamespace(config=None))
    p = Principal(kind="person", id="corp:id/1", name="corp:alice")

    def req(auth: str) -> SimpleNamespace:
        headers = {"authorization": auth, "origin": "https://evil.example"}
        return SimpleNamespace(headers=headers, method="POST", query_params={})

    auth = SimpleNamespace(public_url="https://testserver")
    store.daemon.config = SimpleNamespace(auth=auth)
    assert store.check_csrf(req("Bearer jwsess_x"), p, via_bearer=True) is None
    # how the session was found decides, not the header
    assert store.check_csrf(req("Bearer jwsess_x"), p, via_bearer=False) is not None
    # older callers: an empty bearer never exempts
    assert store.check_csrf(req("Bearer "), p) is not None
    assert store.check_csrf(req("Bearer  "), p) is not None
    assert store.check_csrf(req("Bearer jwsess_x"), p) is None


# ------------------------------------------------------------------ https
@pytest.mark.parametrize(
    ("kind", "field", "url"),
    [
        ("oidc", "issuer", "http://login.example.com"),
        ("github", "web", "http://ghe.example.com"),
        ("github", "api", "http://ghe.example.com/api/v3"),
    ],
)
def test_provider_urls_must_be_https_except_loopback(idp, kind, field, url):
    p = provider_cfg(idp, kind)
    cfg = auth_config(idp, p)
    cfg.auth.providers[0] = p.model_copy(update={field: url})
    assert any(f".{field}: must be https" in e for e in _errors(cfg))
    cfg.auth.providers[0] = p.model_copy(update={field: "http://127.0.0.1:9/x"})
    assert not any("must be https" in e for e in _errors(cfg))


@pytest.mark.parametrize("key", ["token_endpoint", "userinfo_endpoint"])
def test_discovery_refuses_a_cleartext_endpoint(monkeypatch, key):
    cfg = ProviderConfig(name="corp", kind="oidc", client_id="me", issuer="https://i.example")
    doc = {
        "issuer": "https://i.example",
        "authorization_endpoint": "https://i.example/a",
        "token_endpoint": "https://i.example/t",
        "userinfo_endpoint": "https://i.example/u",
        key: "http://i.example/x",
    }
    monkeypatch.setattr(oidc, "_http", lambda *a, **k: doc)
    with pytest.raises(oidc.LoginError) as e:
        oidc.OIDCProvider(cfg).discovery()
    assert e.value.reason == "bad_discovery"
    doc[key] = "http://localhost:8080/x"
    assert oidc.OIDCProvider(cfg).discovery()[key] == doc[key]


# ------------------------------------------------------------------ allow-list pins
@pytest.mark.parametrize(
    ("allow", "name"),
    [({"orgs": ["acme"]}, "acme"), ({"teams": ["acme/fw"]}, "acme/fw")],
)
def test_allow_list_group_names_are_pinned_to_ids(tmp_path, allow, name):
    """An org or team renamed and its old name taken by another: no longer allowed."""
    cfg = AllowConfig(**allow)

    def ok(gid: str) -> bool:
        return oidc.allowed(
            cfg,
            login="alice",
            groups={(name, gid)},
            email=None,
            email_verified=False,
            kind="github",
            provider="github",
            subject="1",
            home=tmp_path,
        )

    assert ok("100")
    assert ok("100")
    assert not ok("666")  # the same name, another org
    assert roles.Pins.at(tmp_path).load() == {f"github:@{name}": "100"}


def test_allow_list_user_names_are_pinned_to_ids(tmp_path):
    cfg = AllowConfig(users=["alice"])

    def ok(subject: str) -> bool:
        return oidc.allowed(
            cfg,
            login="Alice",
            groups=set(),
            email=None,
            email_verified=False,
            kind="github",
            provider="github",
            subject=subject,
            home=tmp_path,
        )

    assert ok("1")
    assert not ok("2")


@pytest.mark.plugin("auth")
def test_a_renamed_org_ends_live_sessions(started, idp, home):
    """The allow-list is checked on every request, with the pins."""
    d = started(auth_config(idp, provider_cfg(idp, "github")))
    b = browser(d)
    web_login(b, idp)
    assert me(b).status_code == 200
    pins = roles.Pins.at(home)
    assert "github:@acme" in pins.load()
    data = pins.load()
    data["github:@acme"] = "someone-else"
    pins.path.write_text(json.dumps(data))
    assert me(b).status_code == 401


# ------------------------------------------------------------------ role subjects
@pytest.mark.plugin("auth")
def test_an_oidc_login_subject_is_a_config_error():
    cfg = Config.model_construct(
        auth=AuthConfig(
            public_url="https://x",
            admins=["corp:alice", "corp:id/abc", "corp:@firmware", "gh:bob"],
            providers=[
                ProviderConfig(name="corp", kind="oidc", client_id="c", issuer="https://i"),
                ProviderConfig(name="gh", kind="github", client_id="c"),
            ],
        ),
        repos=[
            RepoConfig(url="https://github.com/acme/fw", roles=RolesConfig(viewer=["corp:carol"]))
        ],
        labs=[],
    )
    errors = roles.validate_config(cfg)
    with pytest.raises(ValueError, match="isn't stable"):
        Config.model_validate(cfg.model_dump())
    assert any(e.startswith("auth.admins[0]:") and "corp:id/<sub>" in e for e in errors)
    assert any(e.startswith("repos[0].roles.viewer[0]:") for e in errors)
    assert len(errors) == 2, errors


# ------------------------------------------------------------------ forge actors
def test_a_forge_actor_with_an_author_id_is_named_by_it():
    a = forge_actor("github", "maint", author_id=583231)
    assert a.id == "forge:github:id/583231" and a.name == "maint"
    assert forge_actor("github", "maint").id == "forge:github:maint"


# ------------------------------------------------------------------ the CLI's login transport
@pytest.mark.plugin("auth")
@pytest.mark.parametrize("url", ["http://ci.example.com", "http://10.0.0.5:8470", "ci.example"])
def test_cli_login_refuses_plain_http_to_another_machine(xdg, monkeypatch, url):
    """The device flow's answer carries a session: refused before anything is sent."""
    from typer.testing import CliRunner

    from jigworks.cli import app as cli_app
    from jigworks.service.auth import cli as cli_login
    from jigworks.service.auth import credentials

    sent: list[str] = []

    class Fake:
        def post(self, path, body):
            sent.append(path)
            raise AssertionError("nothing may be sent")

    monkeypatch.setattr(cli_login, "_client", lambda url, secret: Fake())
    r = CliRunner().invoke(cli_app, ["login", "--url", url])
    assert r.exit_code == 2, r.output
    assert "https://" in r.output and sent == []
    assert credentials.load(url) is None


@pytest.mark.plugin("auth")
@pytest.mark.parametrize(
    "url", ["https://ci.example.com", "http://127.0.0.1:8470", "http://localhost"]
)
def test_cli_login_goes_ahead_over_https_or_loopback(xdg, monkeypatch, url):
    from typer.testing import CliRunner

    from jigworks.cli import app as cli_app
    from jigworks.sched.client import DaemonError
    from jigworks.service.auth import cli as cli_login

    sent: list[str] = []

    class Fake:
        def post(self, path, body):
            sent.append(path)
            raise DaemonError("stop here")

    monkeypatch.setattr(cli_login, "_client", lambda url, secret: Fake())
    r = CliRunner().invoke(cli_app, ["login", "--url", url])
    assert sent == ["/auth/device"], r.output


# ------------------------------------------------------------------ OIDC allow.users
def _oidc_auth(users: list[str], kind: str = "oidc") -> dict:
    p = {"name": "corp", "kind": kind, "client_id": "c", "allow": {"users": users}}
    if kind == "oidc":
        p["issuer"] = "https://idp.example"
    return {
        "api": {"listen": "127.0.0.1:8470"},
        "auth": {"public_url": "https://jw.example", "providers": [p]},
    }


@pytest.mark.plugin("auth")
def test_oidc_allow_users_lists_verified_emails_or_subjects_not_names():
    """An OIDC provider's preferred_username may be anyone's to set: a bare name in
    allow.users is a config error; an email or id/<sub> is fine (GitHub logins still are)."""
    with pytest.raises(ValueError, match=r"allow.users: alice: .*id/<subject>"):
        Config.model_validate(_oidc_auth(["alice", "bob@corp.example", "id/abc"]))
    Config.model_validate(_oidc_auth(["bob@corp.example", "id/abc"]))
    Config.model_validate(_oidc_auth(["alice"], kind="github"))


def test_an_oidc_allow_users_name_never_matches_a_login(tmp_path):
    """Even unchecked, a bare name matches no OIDC login (and pins nothing); id/<sub> matches
    the subject exactly."""

    def ok(users: list[str], subject: str) -> bool:
        return oidc.allowed(
            AllowConfig(users=users),
            login="alice",
            groups=frozenset(),
            email=None,
            email_verified=False,
            kind="oidc",
            provider="corp",
            subject=subject,
            home=tmp_path,
        )

    assert not ok(["alice"], "attacker-sub")
    assert not ok(["alice"], "alice-sub")
    assert not (tmp_path / "auth" / "pins.json").exists()
    assert ok(["id/alice-sub"], "alice-sub")
    assert not ok(["id/alice-sub"], "ALICE-SUB")
    assert not ok(["id/alice-sub"], "attacker-sub")
