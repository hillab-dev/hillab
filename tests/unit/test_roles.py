"""People's roles (decision 0016, section 4.2, and 0043): subjects, grants, pins, checks."""

from __future__ import annotations

import stat

import pytest

from hillab import audit, policy
from hillab.home import (
    ApiConfig,
    AuthConfig,
    Config,
    LabConfig,
    ProjectPolicy,
    ProviderConfig,
    RepoConfig,
    RolesConfig,
)
from hillab.principal import Principal
from hillab.service.auth import roles
from hillab.service.auth.access import AccessData
from tests.helpers.access import given, save
from tests.helpers.ports import free_port

FW = "https://github.com/acme/fw"
DOCS = "https://github.com/acme/docs"


def person(
    login: str = "alice",
    subject: str = "100",
    groups: tuple[tuple[str, str], ...] = (),
    provider: str = "github",
) -> Principal:
    return Principal(
        kind="person",
        id=f"{provider}:id/{subject}",
        name=f"{provider}:{login}",
        provider=provider,
        login=login,
        subject=subject,
        groups=frozenset(groups),
    )


def provider(name: str = "github", kind: str = "github") -> ProviderConfig:
    return ProviderConfig(
        name=name,
        kind=kind,  # type: ignore[arg-type]
        client_id="x",
        issuer="https://idp.example" if kind == "oidc" else None,
        allow={"users": ["alice" if kind == "github" else "id/alice"]},  # type: ignore[arg-type]
    )


def auth(admins: list[str] | None = None) -> AuthConfig:
    return AuthConfig(
        public_url="https://hl.example",
        admins=admins or [],
        providers=[provider(), provider("corp", "oidc")],
    )


def config(**kw) -> Config:
    defaults = {
        "api": ApiConfig(listen=f"127.0.0.1:{free_port()}"),  # login needs the TCP listener
        "auth": auth(),
        "repos": [
            RepoConfig(url=FW),
            RepoConfig(url=DOCS),
        ],
        "labs": [LabConfig(id="guest-bench")],
    }
    return Config(**{**defaults, **kw})


ACCESS = given(
    {
        "fw": {
            "maintainer": ["github:Alice", "github:@acme/fw-leads"],
            "developer": ["github:@acme/firmware", "corp:@engineering"],
            "viewer": ["*"],
        },
        "docs": {"developer": ["github:id/200"]},
    },
    labs={"guest-bench": ["github:bob"]},
)


def granted(p: Principal, cfg: Config, home, access: AccessData = ACCESS) -> Principal:
    """The person as a request sees them, with these grants in the home's access file."""
    save(home, access)
    return roles.grants(p, cfg, home=home)


# ------------------------------------------------------------------ subjects
@pytest.mark.parametrize(
    ("text", "kind", "provider", "name"),
    [
        ("*", "any", "", ""),
        ("github:alice", "login", "github", "alice"),
        ("github:@acme/fw-leads", "group", "github", "acme/fw-leads"),
        ("github:@acme", "group", "github", "acme"),
        ("corp:@engineering", "group", "corp", "engineering"),
        ("github:id/583231", "id", "github", "583231"),
        ("corp:id/alice@acme.example", "id", "corp", "alice@acme.example"),
    ],
)
def test_subjects_parse(text, kind, provider, name):
    s = roles.parse_subject(text)
    assert (s.kind, s.provider, s.name) == (kind, provider, name)


@pytest.mark.parametrize(
    "text",
    [
        "alice",
        "github:",
        "github:alice@example.com",
        "github:@alice@example.com",
        "id/alice@example.com",
        "github:@",
        "GitHub:alice",
        "github:id/",
        " x",
    ],
)
def test_malformed_subjects_are_refused(text):
    with pytest.raises(ValueError):
        roles.parse_subject(text)


# ------------------------------------------------------------------ grants
def test_tokens_and_the_socket_are_unchanged():
    from hillab.principal import local

    p = local("me")
    assert roles.grants(p, config()) is p


def test_roles_are_the_union_of_matches_and_logins_ignore_case(tmp_path):
    p = granted(person("ALICE", groups=(("acme/firmware", "7"),)), config(), tmp_path)
    assert p.roles == ("maintainer:fw",)  # the highest role per project
    assert p.projects == ("fw",) and p.labs == ()
    assert "read" in p.scopes and "submit" in p.scopes and "admin" not in p.scopes


def test_teams_groups_ids_and_star(tmp_path):
    dev = granted(person("carol", "300", (("acme/firmware", "7"),)), config(), tmp_path)
    assert dev.roles == ("developer:fw",)
    oidc = granted(
        person("dave", "s-1", (("Engineering", "g1"),), provider="corp"), config(), tmp_path
    )
    assert oidc.roles == ("developer:fw",)
    by_id = granted(person("whoever", "200"), config(), tmp_path)
    assert by_id.roles == ("developer:docs", "viewer:fw")
    anyone = granted(person("zed", "999"), config(), tmp_path)
    assert anyone.roles == ("viewer:fw",) and anyone.projects == ("fw",)


def test_no_match_means_no_rights_reads_included(tmp_path):
    access = given({"fw": {"maintainer": ["github:alice"]}})
    p = granted(person("mallory", "66"), config(), tmp_path, access)
    assert p.roles == () and p.projects == () and p.labs == () and p.scopes == frozenset()
    assert not policy.allows(p, "read")


def test_a_repo_nobody_has_a_role_in_is_admins_only(tmp_path):
    cfg = config(labs=[])
    assert roles.grants(person(), cfg, home=tmp_path).roles == ()  # no access file at all
    assert granted(person(), cfg, tmp_path, given({"docs": {"viewer": ["*"]}})).roles == (
        "viewer:docs",
    )


def test_lab_admins_and_admins(tmp_path):
    bob = granted(person("bob", "2"), config(), tmp_path)
    assert set(bob.roles) == {"viewer:fw", "lab-admin:guest-bench"}
    assert bob.labs == ("guest-bench",)
    root = granted(person("root", "1"), config(auth=auth(["github:root"])), tmp_path)
    assert root.roles == ("admin",)
    assert root.labs is None and root.projects is None and "admin" in root.scopes
    assert policy.allows(root, "shutdown") and policy.allows(root, "tokens.manage")


def test_without_auth_a_person_gets_nothing(tmp_path):
    cfg = Config(repos=[RepoConfig(url=FW)])
    assert roles.grants(person(), cfg).roles == ()
    assert granted(person(), cfg, tmp_path).roles == ()


def test_without_a_home_only_config_admins_count():
    assert roles.grants(person(), config()).roles == ()
    assert roles.grants(person(), config(auth=auth(["github:alice"]))).roles == ("admin",)


def test_an_admin_grant_is_as_good_as_configs(tmp_path):
    p = granted(person("root", "1"), config(), tmp_path, given(admins=["github:id/1"]))
    assert p.roles == ("admin",) and p.labs is None and p.projects is None


def test_what_config_still_says_gives_nothing(tmp_path):
    cfg = config(
        repos=[RepoConfig(url=FW, roles=RolesConfig(maintainer=["github:alice"], viewer=["*"]))],
        labs=[LabConfig(id="guest-bench", admins=["github:alice"])],
    )
    assert roles.grants(person(), cfg, home=tmp_path).roles == ()


def test_a_grant_for_a_project_or_lab_config_doesnt_have_gives_nothing(tmp_path):
    access = given({"gone": {"maintainer": ["github:alice"]}}, labs={"old": ["github:alice"]})
    p = granted(person(), config(), tmp_path, access)
    assert p.roles == () and p.scopes == frozenset()
    assert not roles.Pins.at(tmp_path).load(), "and pins no name"


def test_a_login_at_an_oidc_provider_never_matches(tmp_path):
    """Refused when granted, but the provider's kind may have changed since: its logins are
    then names people choose themselves."""
    access = given({"fw": {"maintainer": ["corp:alice"]}}, admins=["corp:alice"])
    p = person("alice", "s-1", provider="corp")
    assert granted(p, config(), tmp_path, access).roles == ()
    assert explained(p, config(), tmp_path, access).grants == []


def test_an_access_file_that_cant_be_read_raises(tmp_path):
    save(tmp_path, ACCESS)
    (tmp_path / "auth" / "access.json").write_text("{")
    with pytest.raises(ValueError):
        granted(person(), config(), tmp_path)


@pytest.mark.plugin("auth")
def test_email_is_never_a_subject():
    with pytest.raises(ValueError, match="email"):
        Config(
            auth=auth(),
            repos=[RepoConfig(url=FW, roles=RolesConfig(maintainer=["github:a@example.com"]))],
        )


def test_an_id_with_an_at_sign_is_that_account_never_an_email(tmp_path):
    access = given({"fw": {"maintainer": ["corp:id/alice@acme.example"]}})
    p = person("x", "alice@acme.example", provider="corp")
    assert granted(p, config(), tmp_path, access).roles == ("maintainer:fw",)
    by_login = person("alice@acme.example", "s-1", provider="corp")
    assert granted(by_login, config(), tmp_path, access).roles == ()


# ------------------------------------------------------------------ pins
def test_names_are_pinned_to_ids_and_a_rename_loses_access(tmp_path):
    cfg = config()
    first = granted(person("alice", "100"), cfg, tmp_path)
    assert first.roles == ("maintainer:fw",)
    pins = tmp_path / "auth" / "pins.json"
    assert stat.S_IMODE(pins.stat().st_mode) == 0o600
    assert '"github:alice": "100"' in pins.read_text()

    # someone else takes the name "alice": no maintainer, an audit event
    with audit.capture() as events:
        imposter = granted(person("alice", "666"), cfg, tmp_path)
    assert imposter.roles == ("viewer:fw",)  # only the "*" viewer
    [ev] = [e for e in events if e["kind"] == "auth.pin_mismatch"]
    assert ev["details"]["name"] == "github:alice" and ev["details"]["pinned_id"] == "100"
    # the original person still has it
    assert granted(person("alice", "100"), cfg, tmp_path).roles == ("maintainer:fw",)


def test_teams_are_pinned_too(tmp_path):
    cfg = config()
    ok = granted(person("x", "1", (("acme/fw-leads", "t1"),)), cfg, tmp_path)
    assert ok.roles == ("maintainer:fw",)
    # the team was deleted and a new one made with the same name
    again = granted(person("y", "2", (("acme/fw-leads", "t9"),)), cfg, tmp_path)
    assert again.roles == ("viewer:fw",)


def test_an_id_subject_needs_no_pin(tmp_path):
    granted(person("whoever", "200"), config(), tmp_path)
    pins = tmp_path / "auth" / "pins.json"
    assert not pins.exists() or "id/" not in pins.read_text()


# ------------------------------------------------------------------ config checks
def _errors(**kw) -> str:
    with pytest.raises(ValueError) as e:
        config(**kw)
    return str(e.value)


@pytest.mark.plugin("auth")
def test_config_errors_name_the_path():
    err = _errors(
        repos=[
            RepoConfig(url=FW),
            RepoConfig(url=DOCS),
            RepoConfig(url="https://x.example/y", roles=RolesConfig(maintainer=["a", "github:ok"])),
        ]
    )
    assert "repos[2].roles.maintainer[0]" in err

    err = _errors(repos=[RepoConfig(url=FW, roles=RolesConfig(developer=["gitlab:alice"]))])
    assert "repos[0].roles.developer[0]" in err and "'gitlab'" in err

    for kw, path in (
        ({"repos": [RepoConfig(url=FW, roles=RolesConfig(maintainer=["*"]))]}, "maintainer[0]"),
        ({"auth": auth(["*"])}, "auth.admins[0]"),
        ({"labs": [LabConfig(id="l", admins=["*"])]}, "labs[0].admins[0]"),
    ):
        err = _errors(**kw)
        assert path in err and "viewer" in err, err

    err = _errors(repos=[RepoConfig(url=FW), RepoConfig(url="https://gitlab.example/other/fw")])
    assert "repos[1]" in err and "'fw'" in err


@pytest.mark.plugin("auth")
def test_roles_and_lab_admins_need_auth():
    with pytest.raises(ValueError, match=r"repos\[0\]\.roles"):
        Config(repos=[RepoConfig(url=FW, roles=RolesConfig(viewer=["*"]))])
    with pytest.raises(ValueError, match=r"labs\[0\]\.admins"):
        Config(labs=[LabConfig(id="l", admins=["github:bob"])])
    # without any of it: as before (two repos need two project names, auth or not)
    Config(repos=[RepoConfig(url=FW), RepoConfig(url="https://gitlab.example/other/fw2")])


def test_warnings():
    cfg = config(
        repos=[RepoConfig(url=FW, policy=ProjectPolicy(override=["maintainer", "lab-admin"]))],
        labs=[LabConfig(id="guest-bench", projects=["other"])],
    )
    access = given(labs={"guest-bench": ["github:bob"]})
    ws = roles.access_warnings(cfg, access)
    assert any("auth.admins is empty" in w for w in ws)
    assert any("repos[0].policy.override" in w for w in ws)
    allowed = config(
        auth=auth(["github:root"]),
        repos=[RepoConfig(url=FW, policy=ProjectPolicy(override=["lab-admin"]))],
    )
    assert roles.access_warnings(allowed, access) == []
    assert len(roles.access_warnings(allowed, given())) == 1  # nobody is lab-admin of it
    by_grant = config(repos=[RepoConfig(url=FW)])
    assert roles.access_warnings(by_grant, given(admins=["github:root"])) == []


def test_the_coordinator_wont_start_while_config_has_roles():
    legacy = config(
        repos=[RepoConfig(url=FW, roles=RolesConfig(viewer=["*"], maintainer=["github:alice"]))],
        labs=[LabConfig(id="guest-bench", admins=["github:bob"])],
    )
    why = roles.start_refusal(legacy)
    assert why is not None and "hil access import" in why
    for entry in (
        "repos[0].roles.viewer[0]: *",
        "repos[0].roles.maintainer[0]: github:alice",
        "labs[0].admins[0]: github:bob",
    ):
        assert entry in why
    # auth.admins stays in config, and an empty roles: holds nothing
    empty = [RepoConfig(url=FW, roles=RolesConfig())]
    assert roles.start_refusal(config(auth=auth(["github:root"]), repos=empty)) is None


def test_token_warnings(tmp_path):
    from hillab.api import tokens as tokens_mod
    from hillab.api.tokens import TokenRegistry

    path = tmp_path / "tokens.json"
    store = TokenRegistry(path)
    store.create("ci", ["read"], projects=["fw", "nope"])
    store.create("lab", ["lab"], labs=["guest-bench", "ghost"])
    ws = tokens_mod.token_warnings(config(), path)
    assert any("'nope'" in w for w in ws) and any("'ghost'" in w for w in ws)
    assert not any("'fw'" in w or "'guest-bench'" in w for w in ws)


# ------------------------------------------------------------------ where roles come from
def explained(p: Principal, cfg: Config, tmp_path, access: AccessData = ACCESS):
    return roles.explain(p, cfg, roles.PinsSnapshot.at(tmp_path), access)


def test_explain_names_every_grant_that_gives_the_role(tmp_path):
    p = person(groups=(("acme/fw-leads", "7"), ("acme/firmware", "8")))
    why = explained(p, config(), tmp_path)
    alice, leads = ACCESS.grants[:2]
    assert [g.json() for g in why.grants] == [
        {
            "role": "maintainer",
            "project": "fw",
            "lab": None,
            "from": [
                {
                    "grant": alice.id,
                    "path": None,
                    "subject": "github:Alice",
                    "group": False,
                    "by": "root",
                    "at": alice.at,
                },
                {
                    "grant": leads.id,
                    "path": None,
                    "subject": "github:@acme/fw-leads",
                    "group": True,
                    "by": "root",
                    "at": leads.at,
                },
            ],
        }
    ]
    # the lower roles' grants match too, so they aren't "unmatched"
    assert "github:@acme/firmware" in why.matched and "github:bob" not in why.matched


def test_explain_names_config_admins_by_path_and_granted_ones_by_grant(tmp_path):
    access = given(admins=["github:id/100"])
    why = explained(person(), config(auth=auth(["github:x", "github:alice"])), tmp_path, access)
    assert [(g.role, g.where) for g in why.grants] == [("admin", None)]
    assert [(s["path"], s["grant"]) for s in why.grants[0].json()["from"]] == [
        ("auth.admins[1]", None),
        (None, access.grants[0].id),
    ]


def test_explain_agrees_with_grants(tmp_path):
    configs = [config(), config(auth=auth(["github:alice"])), config(auth=auth(["corp:@ops"]))]
    people = [
        person(),
        person("bob", "101"),
        person("carol", "200"),
        person("dave", "300", (("acme/firmware", "8"),)),
        person("alice", "alice", (("ops", "ops"), ("engineering", "engineering")), "corp"),
        person("nobody", "9", provider="gone"),
    ]
    for n, cfg in enumerate(configs):
        for p in people:
            home = tmp_path / f"{n}-{p.provider}-{p.login}"
            said = explained(p, cfg, home).grants
            got = granted(p, cfg, home).roles
            assert sorted(f"{g.role}:{g.where}" if g.where else g.role for g in said) == sorted(got)
            assert explained(p, cfg, home).grants == said, "the same once the names are pinned"


def test_explain_pins_nothing_and_audits_nothing(tmp_path):
    from hillab import audit

    pins = tmp_path / "auth" / "pins.json"
    explained(person(), config(), tmp_path)
    assert not pins.exists()
    granted(person(), config(), tmp_path)
    before = pins.read_bytes()
    with audit.capture() as events:
        why = explained(person(subject="999"), config(), tmp_path)  # another alice
    assert events == [] and pins.read_bytes() == before
    assert why.pinned_to_another == {"github:Alice"}
    assert [g.role for g in why.grants] == ["viewer"]  # by "*" only
