"""Login through Google and Microsoft Entra ID (decision 0043, section 7), against the fake
provider with the claims each documents. Neither has been tried against the real thing."""

from __future__ import annotations

import urllib.request
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from hillab import audit
from hillab.api.tokens import TokenRegistry
from hillab.home import AllowConfig, ProviderConfig
from hillab.service.auth import oidc
from hillab.service.auth.people import person_t
from hillab.service.auth.sessions import COOKIE, session_t
from tests.helpers.fake_idp import CLIENT_ID, CLIENT_SECRET, OID, TENANT
from tests.unit.test_login import (  # noqa: F401  (fixtures)
    approve,
    auth_config,
    browser,
    idp,
    me,
    poll,
    start_device,
    started,
    web_login,
)

GROUPS = oidc.GOOGLE_GROUPS_SCOPE
WITH_GROUPS = [*oidc.OIDC_SCOPES, GROUPS]
TRANSITIVE, DIRECT = "searchTransitiveGroups", "searchDirectGroups"
FW_ID = "0049d944-a805-4680-9f54-3ab292090309"
OVERAGE = {
    "_claim_names": {"groups": "src1"},
    "_claim_sources": {"src1": {"endpoint": "https://evil.example/users/x/getMemberObjects"}},
}


def google(scopes: list[str] | None = None, **allow) -> ProviderConfig:
    return ProviderConfig(
        name="corp",
        kind="google",
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        scopes=scopes,
        allow=AllowConfig(**(allow or {"domains": ["acme.example"]})),
    )


def entra(tenant: str | None = TENANT, **allow) -> ProviderConfig:
    return ProviderConfig(
        name="corp",
        kind="entra",
        tenant=tenant,
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        allow=AllowConfig(**(allow or {"users": [f"id/{OID}"]})),
    )


def group(address: str, ident: str) -> dict:
    return {"groupKey": {"id": address}, "group": f"groups/{ident}", "relationType": "DIRECT"}


@pytest.fixture
def as_google(idp, monkeypatch):  # noqa: F811
    idp.shape = "google"
    monkeypatch.setattr(oidc, "GOOGLE_ISSUER", idp.url)
    monkeypatch.setattr(oidc, "GOOGLE_GROUPS_API", f"{idp.url}/v1")
    return idp


@pytest.fixture
def as_entra(idp, monkeypatch):  # noqa: F811
    idp.shape = "entra"
    monkeypatch.setattr(oidc, "ENTRA_LOGIN", idp.url)
    monkeypatch.setattr(oidc, "ENTRA_GRAPH", f"{idp.url}/v1.0")
    return idp


def exchange(idp, cfg: ProviderConfig) -> oidc.Identity:  # noqa: F811
    """A login at the provider alone, without a coordinator."""
    p = oidc.provider(cfg)
    verifier = oidc.random_token()
    url = p.authorize_url("https://x/cb", "state", oidc.pkce_challenge(verifier), "nonce")
    code = parse_qs(urlsplit(idp.approve(url)).query)["code"][0]
    return p.exchange(code, "https://x/cb", verifier, "nonce")


def refused(started, idp, cfg: ProviderConfig) -> tuple[str, str]:  # noqa: F811
    """A web login that must fail: the audited reason and the page."""
    b = browser(started(auth_config(idp, cfg)))
    with audit.capture() as events:
        r = web_login(b, idp)
    assert r.status_code == 403 and COOKIE not in r.headers.get("set-cookie", "")
    assert me(b).status_code == 401
    return events[0]["details"]["reason"], r.text


def errors(cfg: ProviderConfig) -> str:
    return "\n".join(oidc.KINDS[cfg.kind].config_errors(cfg, "p"))


# ------------------------------------------------------------------ Google
@pytest.mark.posix_only
@pytest.mark.plugin("auth")
def test_google_login_needs_no_group_setup(started, as_google):  # noqa: F811
    b = browser(started(auth_config(as_google, google())))
    assert web_login(b, as_google).status_code == 302
    s = me(b).json()
    assert s["id"] == "corp:id/583231" and s["name"] == "corp:alice@acme.example"
    assert s["groups"] == [] and as_google.asked == []


def test_google_issuer_with_and_without_its_scheme(monkeypatch):
    p = oidc.provider(google())
    assert isinstance(p, oidc.OIDCProvider)
    assert p.issued("https://accounts.google.com") and p.issued("accounts.google.com")
    assert not p.issued("http://accounts.google.com") and not p.issued("evil.example")
    assert not p.issued("https://accounts.google.com.evil.example")


@pytest.mark.posix_only
@pytest.mark.plugin("auth")
@pytest.mark.parametrize("hd", [None, "other.example"])
def test_google_domains_match_hd_never_the_email(started, as_google, hd):  # noqa: F811
    """alice@acme.example is verified, but the account isn't in acme.example's Workspace."""
    as_google.claims = {"hd": hd}
    reason, _ = refused(started, as_google, google(domains=["acme.example"]))
    assert reason == "not_allowed"


@pytest.mark.posix_only
@pytest.mark.plugin("auth")
def test_google_email_it_isnt_authoritative_for(started, as_google):  # noqa: F811
    """A Google account on someone else's mail: "verified" once, maybe another's by now."""
    as_google.claims = {"hd": None}
    reason, page = refused(started, as_google, google(users=["alice@acme.example"]))
    assert reason == "not_allowed" and "id/583231" in page


@pytest.mark.parametrize(
    ("claims", "verified"),
    [
        ({}, True),
        ({"email_verified": "true"}, True),
        ({"email_verified": False}, False),
        ({"email_verified": "false"}, False),
        ({"hd": None}, False),
        ({"hd": None, "email": "a@gmail.com"}, True),
        ({"hd": None, "email": "a@notgmail.com"}, False),
        ({"hd": None, "email": "a@gmail.com", "email_verified": None}, False),
    ],
)
def test_google_verified_emails(as_google, claims, verified):
    as_google.claims = claims
    ident = exchange(as_google, google())
    assert ident.email_verified is verified
    assert (ident.login == ident.subject) is not verified  # an unverified email is no login


def test_google_groups_with_nested_ones(as_google):
    as_google.groups_api[TRANSITIVE] = [
        (200, {"memberships": [group("Firmware@acme.example", "a1")], "nextPageToken": "n"}),
        (200, {"memberships": [group("all@acme.example", "b2")]}),
    ]
    as_google.user.email = "o'brien@acme.example"
    ident = exchange(as_google, google(WITH_GROUPS))
    assert ident.groups == {
        ("acme.example/firmware", "groups/a1"),
        ("acme.example/all", "groups/b2"),
    }
    assert ident.groups_missing is None
    first, second = as_google.asked
    assert first["query"]["query"].startswith("member_key_id == 'o\\'brien@acme.example' && ")
    assert second["query"]["pageToken"] == "n"


def test_google_falls_back_to_direct_groups_and_says_so(as_google):
    as_google.groups_api[DIRECT] = (200, {"memberships": [group("fw@acme.example", "a1")]})
    ident = exchange(as_google, google(WITH_GROUPS))
    assert ident.groups == {("acme.example/fw", "groups/a1")}
    assert ident.groups_missing and "may be missing" in ident.groups_missing


@pytest.mark.parametrize(
    "answers",
    [
        {},  # both 403
        {TRANSITIVE: (500, {})},
        {TRANSITIVE: (200, [])},
        {TRANSITIVE: (200, {"memberships": "x"})},
        {TRANSITIVE: (200, {"nextPageToken": "again"})},  # never ends
    ],
)
def test_google_groups_that_cant_be_read_are_unknown_and_login_works(as_google, answers):
    as_google.groups_api = answers
    ident = exchange(as_google, google(WITH_GROUPS))
    assert ident.groups == frozenset()
    assert ident.groups_missing and "couldn't be read" in ident.groups_missing


def test_google_groups_not_granted_or_not_asked_for(as_google):
    as_google.scope = "openid email profile"  # the person unticked it
    ident = exchange(as_google, google(WITH_GROUPS))
    assert "wasn't given access" in (ident.groups_missing or "")
    ident = exchange(as_google, google())
    assert "isn't set up to ask" in (ident.groups_missing or "")
    assert as_google.asked == []


def test_google_group_names_are_pinned_to_their_id(home):
    cfg = google(WITH_GROUPS, groups=["acme.example/fw"])

    def member(gid: str) -> oidc.Identity:
        return oidc.Identity("corp", "1", "a", groups=frozenset({("acme.example/fw", gid)}))

    assert oidc.identity_allowed(member("groups/a1"), cfg, home)
    assert not oidc.identity_allowed(member("groups/zz"), cfg, home)  # deleted, made again


@pytest.mark.parametrize(
    ("cfg", "says"),
    [
        (google(domains=["Gmail.com"]), "isn't an organization's domain"),
        (google(WITH_GROUPS, groups=["fw@acme.com"]), "acme.com/firmware"),
        (google(groups=["acme.com/fw"]), GROUPS),
        (google(["openid"], domains=["a.com"]), "must include email"),
        (google(users=["alice"]), "list a verified email"),
        (google(orgs=["acme"]), "use groups"),
        (google().model_copy(update={"issuer": "https://x"}), "p.issuer: remove it"),
        (google().model_copy(update={"client_secret": None}), "p.client_secret"),
    ],
)
def test_google_config_errors(cfg, says):
    assert says in errors(cfg)


def test_good_configs_have_no_errors():
    assert not errors(google())
    assert not errors(google(WITH_GROUPS, groups=["acme.com/fw"], users=["a@acme.com", "id/1"]))
    assert not errors(entra(domains=["acme.com"], groups=[FW_ID], users=[f"id/{OID}"]))
    assert not errors(entra(TENANT.upper(), domains=["acme.com"]))


# ------------------------------------------------------------------ Entra
@pytest.mark.posix_only
@pytest.mark.plugin("auth")
def test_entra_login_is_by_object_id(started, as_entra):  # noqa: F811
    as_entra.claims = {"groups": [FW_ID]}
    b = browser(started(auth_config(as_entra, entra(groups=[FW_ID]))))
    assert web_login(b, as_entra).status_code == 302
    s = me(b).json()
    assert s["id"] == f"corp:id/{OID}" and s["groups"] == [FW_ID]
    assert as_entra.asked == []


def test_entra_asks_for_the_least_that_lists_groups(as_entra):
    p = oidc.provider(entra())
    q = parse_qs(urlsplit(p.authorize_url("https://x", "s", "c", "n")).query)
    assert q["scope"] == ["openid profile email User.Read"]


@pytest.mark.posix_only
@pytest.mark.plugin("auth")
@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ({"tid": "99999999-0000-cccc-1111-dddd2222eeee"}, "wrong_tenant"),
        ({"tid": None}, "wrong_tenant"),
        ({"iss": "https://login.microsoftonline.com/common/v2.0"}, "wrong_issuer"),
        ({"oid": None}, "bad_id_token"),
    ],
)
def test_entra_tokens_from_elsewhere_are_refused(started, as_entra, claims, reason):  # noqa: F811
    as_entra.claims = claims
    assert refused(started, as_entra, entra())[0] == reason


@pytest.mark.parametrize(
    ("tenant", "says"),
    [
        *((t, "outside your organization") for t in ("common", "Organizations", "consumers")),
        (oidc.ENTRA_CONSUMERS, "outside your organization"),
        (None, "Directory (tenant) ID"),
        ("contoso.onmicrosoft.com", "a domain name won't do"),
        (f"{TENANT}/../common", "Directory (tenant) ID"),
    ],
)
def test_entra_needs_one_tenant(tenant, says):
    assert says in errors(entra(tenant))


@pytest.mark.parametrize(
    ("cfg", "says"),
    [
        (entra(groups=["firmware"]), "Object ID"),
        (entra(users=["id/OLu859SGc2Sr9ZsqbkG-QbeLgJlb41KcdiPoLYNpSFA"]), "Object ID"),
        (entra(users=[f"id/{OID.replace('1', 'A')}"]), "in lower case"),
        (entra().model_copy(update={"scopes": ["openid", "email"]}), "must include profile"),
        (entra().model_copy(update={"groups_claim": "roles"}), "p.groups_claim"),
    ],
)
def test_entra_config_errors(cfg, says):
    assert says in errors(cfg)


@pytest.mark.plugin("auth")
def test_a_tenant_on_another_kind_is_an_error(idp):  # noqa: F811
    cfg = google().model_copy(update={"tenant": TENANT})
    with pytest.raises(ValueError, match="tenant: only for entra"):
        auth_config(idp, cfg)


@pytest.mark.posix_only
@pytest.mark.plugin("auth")
@pytest.mark.parametrize("edov", [None, False, "true", "1", 1])
@pytest.mark.parametrize(
    "allow", [{"domains": ["acme.example"]}, {"users": ["alice@acme.example"]}]
)
def test_entra_email_without_xms_edov_lets_nobody_in(started, as_entra, edov, allow):  # noqa: F811
    # a tenant's admin can set any address; email_verified isn't Entra's to send
    as_entra.claims = {"email": "alice@acme.example", "email_verified": True, "xms_edov": edov}
    reason, page = refused(started, as_entra, entra(**allow))
    assert reason == "not_allowed" and "xms_edov" in page and f"id/{OID}" in page


def test_entra_email_with_xms_edov(as_entra):
    as_entra.claims = {"email": "alice@acme.example", "xms_edov": True}
    cfg = entra(domains=["acme.example"])
    assert oidc.identity_allowed(exchange(as_entra, cfg), cfg)


def test_entra_overage_asks_graph_never_the_tokens_url(as_entra, monkeypatch):
    hosts: list[str] = []

    class Spy(urllib.request.BaseHandler):
        def http_request(self, req):
            hosts.append(urlsplit(req.full_url).netloc)
            return req

        https_request = http_request

    monkeypatch.setattr(oidc, "_direct", urllib.request.build_opener(oidc._NoRedirect, Spy))
    as_entra.claims = OVERAGE
    as_entra.groups_api["getMemberObjects"] = (200, {"value": [FW_ID.upper()]})
    ident = exchange(as_entra, entra())
    assert ident.groups == {(FW_ID, FW_ID)} and ident.groups_missing is None
    assert as_entra.asked[0]["body"] == {"securityEnabledOnly": False}
    assert hosts == [urlsplit(as_entra.url).netloc]


@pytest.mark.parametrize(
    "answer",
    [
        (403, {"error": {"code": "Authorization_RequestDenied"}}),
        (400, {"error": {"code": "Directory_ResultSizeLimitExceeded"}}),
        (200, {"value": [FW_ID], "@odata.nextLink": "https://evil.example/"}),
        (200, []),
    ],
)
def test_entra_overage_graph_wont_answer(as_entra, answer):
    as_entra.claims = OVERAGE
    as_entra.groups_api["getMemberObjects"] = answer
    ident = exchange(as_entra, entra())
    assert ident.groups == frozenset() and "User.Read" in (ident.groups_missing or "")


@pytest.mark.parametrize("kind", ["google", "entra"])
def test_a_groups_api_cant_send_the_token_elsewhere(request, kind):
    """urllib follows redirects with the Authorization header: these requests must not."""
    fake = request.getfixturevalue(f"as_{kind}")
    there = f"{fake.url}/user"  # answers any bearer it's given
    fake.claims = OVERAGE if kind == "entra" else {}
    fake.groups_api = {"getMemberObjects": (302, there), TRANSITIVE: (302, there)}
    ident = exchange(fake, entra() if kind == "entra" else google(WITH_GROUPS))
    assert ident.groups == frozenset() and "302" in (ident.groups_missing or "")


def test_entra_no_groups_claim_is_unknown_an_empty_one_is_none(as_entra):
    assert "sent no groups" in (exchange(as_entra, entra()).groups_missing or "")
    as_entra.claims = {"groups": []}
    assert exchange(as_entra, entra()).groups_missing is None
    as_entra.claims = {"groups": [FW_ID, "ACME\\firmware"]}  # an on-premises name
    ident = exchange(as_entra, entra())
    assert ident.groups == {(FW_ID, FW_ID)} and "by name" in (ident.groups_missing or "")


# ------------------------------------------------------------------ groups unknown
@pytest.mark.posix_only
@pytest.mark.plugin("auth")
def test_unknown_groups_cost_only_group_roles_and_are_shown(started, home, as_entra):  # noqa: F811
    def config(*admins: str):
        cfg = auth_config(as_entra, entra())
        assert cfg.auth is not None
        return cfg.model_copy(update={"auth": cfg.auth.model_copy(update={"admins": list(admins)})})

    d = started(config(f"corp:@{FW_ID}"))
    as_entra.claims = OVERAGE
    b = browser(d)
    assert web_login(b, as_entra).status_code == 302
    assert me(b).json()["roles"] == []
    d.config = config(f"corp:@{FW_ID}", f"corp:id/{OID}")
    assert me(b).json()["roles"] == ["admin"]
    d.config = config(f"corp:@{FW_ID}")
    # a command line's session carries it too
    cli = browser(d)
    start = start_device(cli)
    assert approve(b, start["user_code"]).status_code == 200
    assert poll(cli, start).status_code == 200
    with d.index.engine.connect() as c:
        told = c.execute(select(session_t.c.groups_missing)).scalars().all()
        assert len(told) == 2 and all(told)
    _, secret = TokenRegistry(home.tokens).create("ops", ["admin"])
    ops = {"Authorization": f"Bearer {secret}"}
    (alice,) = browser(d).get("/auth/people", headers=ops).json()["people"]
    assert "too many groups" in alice["groups_missing"]
    # the next login reads them: nothing is missing, and the role is there
    as_entra.groups_api["getMemberObjects"] = (200, {"value": [FW_ID]})
    web_login(b, as_entra)
    assert me(b).json()["roles"] == ["admin"]
    (alice,) = browser(d).get("/auth/people", headers=ops).json()["people"]
    assert alice["groups_missing"] is None


@pytest.mark.posix_only
@pytest.mark.plugin("auth")
def test_refused_because_the_groups_are_unknown(started, as_entra):  # noqa: F811
    as_entra.claims = OVERAGE
    reason, page = refused(started, as_entra, entra(groups=[FW_ID]))
    assert reason == "not_allowed" and "User.Read" in page


@pytest.mark.posix_only
@pytest.mark.plugin("auth")
def test_the_hosted_domain_is_checked_on_every_request(started, as_google):  # noqa: F811
    cfg = auth_config(as_google, google())
    d = started(cfg)
    b = browser(d)
    web_login(b, as_google)
    with d.index.engine.connect() as c:
        assert c.execute(select(person_t.c.hosted_domain)).scalar() == "acme.example"
    assert me(b).status_code == 200
    d.config = cfg.model_copy(
        update={"auth": cfg.auth.model_copy(update={"providers": [google(domains=["b.example"])]})}
    )
    assert me(b).status_code == 401


@pytest.mark.posix_only
@pytest.mark.plugin("auth")
def test_the_people_list_checks_the_hosted_domain_as_a_login_does(started, as_google, home):  # noqa: F811
    """Without it, everyone a Workspace domain lets in would be shown as unable to log in."""
    d = started(auth_config(as_google, google()))
    web_login(browser(d), as_google, "corp")
    _, secret = TokenRegistry(home.tokens).create("ops", ["admin"])
    r = browser(d).get("/auth/people", headers={"Authorization": f"Bearer {secret}"})
    (person,) = r.json()["people"]
    assert person["may_log_in"] is True and person["state"] == "waiting"
