"""Maintainers managing their own project's people, invitations that die with their maker's rights,
personal tokens, and the tokens someone leaves behind (decision 0043, sections 9 to 12).

Most of it is what an attacker would try, as a maintainer or with a stolen personal token."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hillab import audit, plugins, policy
from hillab.api import tokens as tokens_mod
from hillab.api.tokens import TokenRegistry
from hillab.cli import app as cli
from hillab.home import ApiConfig, AuthConfig, Config, LabConfig, RepoConfig
from hillab.principal import Principal
from hillab.service.auth.access import AccessFile, Grant, Suspension
from hillab.service.auth.sessions import CSRF_HEADER
from tests.helpers.access import BY, given, save
from tests.helpers.fake_idp import FakeUser
from tests.helpers.ports import free_port
from tests.unit.test_login import (  # noqa: F401  (fixtures)
    PUBLIC,
    browser,
    clock,
    idp,
    me,
    provider_cfg,
    started,
    web_login,
)

pytestmark = [pytest.mark.posix_only, pytest.mark.plugin("auth")]

ORIGIN = {"Origin": PUBLIC}
# at the GitHub-like provider, whose logins can be subjects; all in the org the list lets in
PEOPLE = {
    name: FakeUser(
        sub=sub, login=name, orgs=[("acme", 100)], teams=[("acme", "fw", 200)] if team else []
    )
    for name, sub, team in (
        ("ada", "1", False),
        ("max", "2", False),
        ("dev", "3", False),
        ("zoe", "4", True),
    )
}
OUTSIDER = FakeUser(sub="77", login="bob", orgs=[], teams=[])


def pid(name: str) -> str:
    return f"github:id/{PEOPLE[name].sub}"


def in_path(name: str) -> str:
    return pid(name).replace("/", "~")


def config_for(idp) -> Config:  # noqa: F811
    return Config(
        api=ApiConfig(listen=f"127.0.0.1:{free_port()}"),
        auth=AuthConfig(
            public_url=PUBLIC,
            admins=[pid("ada")],
            providers=[provider_cfg(idp, "github")],
        ),
        repos=[
            RepoConfig(url="https://example.com/acme/fw.git"),
            RepoConfig(url="https://example.com/acme/boot.git"),
        ],
        labs=[
            LabConfig(id="bench", projects=["fw"]),
            LabConfig(id="attic", projects=["boot"]),
        ],
    )


@pytest.fixture
def w(started, idp, home):  # noqa: F811
    d = started(config_for(idp))
    save(home, given({"fw": {"maintainer": [pid("max")]}, "boot": {"viewer": [pid("dev")]}}))
    return SimpleNamespace(
        d=d, idp=idp, home=home, file=AccessFile.at(home), store=TokenRegistry(home.tokens)
    )


def login(w, name: str) -> TestClient:
    w.idp.user = PEOPLE[name]
    b = browser(w.d)
    assert web_login(b, w.idp).status_code == 302
    b.headers.update({CSRF_HEADER: me(b).json()["csrf"], **ORIGIN})
    return b


def bearer(w, secret: str) -> TestClient:
    b = browser(w.d)
    b.headers.update({"Authorization": f"Bearer {secret}"})
    return b


def give(b, subject, role="viewer", project: str | None = "fw", **kw):
    return b.post(
        "/access/grants", json={"subject": subject, "role": role, "project": project, **kw}
    )


def grants(w, project="fw"):
    return sorted((g.subject, g.role) for g in w.file.read().grants if g.project == project)


# ------------------------------------------------------------------ 1. maintainers
def test_a_maintainer_manages_viewers_and_developers(w):
    b = login(w, "max")
    with audit.capture() as events:
        got = [
            give(b, "github:sam"),
            give(b, "github:sam", "developer"),
            give(b, "github:@acme/fw", "developer"),
            give(b, "*"),
        ]
        assert [r.status_code for r in got] == [201] * 4, [r.text for r in got]
        assert grants(w) == [
            ("*", "viewer"),
            ("github:@acme/fw", "developer"),
            (pid("max"), "maintainer"),
            ("github:sam", "developer"),
        ]
        assert b.delete(f"/access/grants/{got[1].json()['id']}").status_code == 200
    assert ("github:sam", "developer") not in grants(w)
    assert {(e["kind"], e["actor"]["id"], e["project"]) for e in events} == {
        ("access.granted", pid("max"), "fw"),
        ("access.removed", pid("max"), "fw"),
    }


@pytest.mark.parametrize(
    "body",
    [
        {"role": "maintainer", "project": "fw"},
        {"role": "admin"},
        {"role": "lab-admin", "lab": "bench"},
        {"role": "viewer", "project": "boot"},
        {"role": "viewer", "project": "no-such-project"},
        {"role": "viewer", "project": "fw", "lab": "bench"},
        {"role": "viewer"},
    ],
)
def test_a_maintainer_cant_give_anything_else(w, body):
    b, before = login(w, "max"), w.file.path.read_bytes()
    with audit.capture() as events:
        for subject in (pid("max"), "github:sam"):
            r = b.post("/access/grants", json={"subject": subject, **body})
            assert r.status_code == 403 and r.json()["code"] == "forbidden", r.text
            r = b.post("/access/preview", json={"subject": subject, **body})
            assert r.status_code == 403
        r = b.post("/access/invites", json=body)
        assert r.status_code == 403
    assert w.file.path.read_bytes() == before
    refused = [(e["kind"], e["outcome"]) for e in events]
    assert refused == [("access.granted", "refused")] * 2 + [("invite.created", "refused")]


def test_a_project_that_isnt_there_looks_like_one_that_isnt_theirs(w):
    b = login(w, "max")
    said = [give(b, "github:sam", project=p).json()["error"] for p in ("boot", "nope")]
    assert said[0].replace("boot", "nope") == said[1]


@pytest.mark.parametrize("how", ["id", "login", "label", "LOGIN"])
def test_a_maintainer_cant_lower_or_remove_a_maintainer(w, how):
    subject = {"id": pid("dev"), "label": pid("dev")}.get(how, "github:dev")
    with w.file.change(config_admins=True) as data:
        g = Grant(subject=subject, label="github:dev", role="maintainer", project="fw", **BY)
        data.grants.append(g)
    b = login(w, "max")
    asked = {"id": pid("dev"), "LOGIN": "github:DEV"}.get(how, "github:dev")
    for role in ("viewer", "developer"):
        r = give(b, asked, role)
        assert r.status_code == 403 and "only an admin" in r.json()["error"], r.text
    r = b.delete(f"/access/grants/{g.id}")
    assert r.status_code == 403
    assert (subject, "maintainer") in grants(w)
    # nor themselves out of the way of an admin's say
    assert give(b, pid("max")).status_code == 403


def test_a_maintainer_cant_touch_the_rest(w):
    b = login(w, "max")
    boot = next(g for g in w.file.read().grants if g.project == "boot")
    other = b.delete(f"/access/grants/{boot.id}")
    gone = b.delete("/access/grants/grant_nope")
    assert other.status_code == gone.status_code == 403
    assert other.json()["error"].replace(boot.id, "X") == gone.json()["error"].replace(
        "grant_nope", "X"
    )
    for method, path in (
        ("POST", f"/access/people/{in_path('dev')}/suspend"),
        ("POST", f"/access/people/{in_path('dev')}/restore"),
        ("GET", "/auth/people"),
        ("GET", "/auth/sessions"),
        ("GET", "/tokens"),
        ("DELETE", "/auth/sessions/s_1"),
        ("DELETE", "/tokens/token_1"),
    ):
        assert b.request(method, path).status_code == 403, path
    assert len(w.file.read().grants) == 2


def test_a_developer_of_the_project_and_a_lab_admin_manage_nobody(w):
    save(w.home, given({"fw": {"developer": [pid("dev")]}}, labs={"bench": [pid("dev")]}))
    b = login(w, "dev")
    assert give(b, "github:sam").status_code == 403
    assert b.get("/access").status_code == 403
    assert b.get("/access/invites").status_code == 403


def test_a_maintainer_needs_a_fresh_login(w, clock):  # noqa: F811
    b = login(w, "max")
    clock[0] += 3700
    for r in (give(b, "github:sam"), b.get("/access"), b.get("/access/invites")):
        assert r.status_code == 401 and "log in again" in r.json()["error"]


@pytest.mark.parametrize("lost", ["role", "suspended", "session"])
@pytest.mark.parametrize("what", ["grant", "remove", "invite", "cancel"])
def test_rights_lost_since_the_request_came_in_are_gone(w, monkeypatch, lost, what):
    """The check under the lock: the first one passed with the roles they had."""
    b = login(w, "max")
    old = give(b, "github:sam").json()["id"]
    made = b.post("/access/invites", json={"role": "viewer", "project": "fw"}).json()["id"]
    if lost == "session":
        w.d.sessions.revoke_person("github", PEOPLE["max"].sub)
    else:
        with w.file.change(config_admins=True) as data:
            if lost == "role":
                data.grants[:] = [g for g in data.grants if g.role != "maintainer"]
            else:
                data.suspended.append(Suspension(person_id=pid("max"), label="github:max", **BY))
    before = w.file.path.read_bytes()
    was = Principal(
        kind="person",
        id=pid("max"),
        name="github:max",
        roles=("maintainer:fw",),
        session_id=w.d.sessions._by_secret(b.cookies["__Host-hl_session"])["id"],
    )
    monkeypatch.setattr(plugins, "identify", lambda *a: was)
    monkeypatch.setattr(plugins, "require_fresh", lambda *a: None)
    r = {
        "grant": lambda: give(b, "github:mallory"),
        "remove": lambda: b.delete(f"/access/grants/{old}"),
        "invite": lambda: b.post("/access/invites", json={"role": "viewer", "project": "fw"}),
        "cancel": lambda: b.delete(f"/access/invites/{made}"),
    }[what]()
    assert r.status_code == 403, r.text
    assert w.file.path.read_bytes() == before


def test_an_admin_token_revoked_since_the_request_came_in(w, monkeypatch):
    entry, secret = w.store.create("ops", ["admin"])
    from hillab.principal import from_token

    w.store.revoke(entry.id)
    monkeypatch.setattr(plugins, "identify", lambda *a: from_token(entry))
    assert give(bearer(w, secret), "github:mallory", "admin", None).status_code == 403
    assert not [g for g in w.file.read().grants if g.role == "admin"]


def test_a_maintainer_sees_only_their_projects(w):
    login(w, "zoe")
    b = login(w, "max")
    give(b, "github:@acme/fw")
    got = b.get("/access").json()
    assert got["all"] is False and got["roles"] == ["viewer", "developer"]
    assert [p["id"] for p in got["projects"]] == ["fw"]
    assert got["labs"] == got["config_admins"] == [] and got["groups"] == ["github:@acme/fw"]
    assert [(g["subject"], g["changeable"]) for g in got["grants"]] == [
        (pid("max"), False),
        ("github:@acme/fw", True),
    ]
    assert not {"zoe", "ada", "boot", "bench"} & set(json.dumps(got).replace('"', " ").split())
    root = login(w, "ada").get("/access").json()
    assert root["all"] is True and "admin" in root["roles"] and len(root["projects"]) == 2


def without_ids(got):
    """A grant's answer without what's new each time."""
    if isinstance(got, dict):
        return {k: without_ids(v) for k, v in got.items() if k not in ("id", "at")}
    return [without_ids(x) for x in got] if isinstance(got, list) else got


def test_a_maintainer_cant_find_out_who_has_logged_in(w):
    """Everything a maintainer can ask about a name or an id is the same whether that person has
    logged in, is an admin, is suspended, or has never been seen."""
    b = login(w, "max")

    def ask(name: str, ident: str) -> list[str]:
        out = []
        for subject in (f"github:{name}", f"github:id/{ident}"):
            body = {"subject": subject, "role": "viewer", "project": "fw"}
            out.append(b.post("/access/preview", json=body).json())
            made = give(b, subject)
            out += [made.json(), give(b, subject, "developer").json(), b.get("/access").json()]
            out.append(b.post("/access/preview", json=body).json())
        # and the name after the id: does the coordinator know they're one?
        out.append(give(b, f"github:{name}").json())
        with w.file.change(config_admins=True) as data:
            data.grants[:] = [g for g in data.grants if g.role == "maintainer"]
        text = json.dumps(without_ids(out), indent=1)
        return text.replace(name, "NAME").replace(f"id/{ident}", "ID").splitlines()

    unknown = ask("sam", "987")
    assert ask("zoe", PEOPLE["zoe"].sub) == unknown  # before she logs in
    login(w, "zoe")
    login(w, "ada")
    assert ask("zoe", PEOPLE["zoe"].sub) == unknown
    assert ask("ada", PEOPLE["ada"].sub) == unknown  # an admin, by config
    # two accounts have had the name: an admin is told their ids
    (w.home.root / "auth" / "pins.json").write_text(json.dumps({"github:zoe": "555"}))
    assert ask("zoe", PEOPLE["zoe"].sub) == unknown
    assert "github:id/555" in give(login(w, "ada"), "github:zoe").json()["error"]
    with w.file.change(config_admins=True) as data:
        data.suspended.append(Suspension(person_id=pid("zoe"), label="github:zoe", **BY))
    assert ask("zoe", PEOPLE["zoe"].sub) == unknown


def test_someone_in_the_project_is_found_by_name(w):
    """Raising someone an admin added from the list doesn't leave two grants."""
    with w.file.change(config_admins=True) as data:
        data.grants.append(
            Grant(subject=pid("dev"), label="github:dev", role="viewer", project="fw", **BY)
        )
    got = give(login(w, "max"), "github:Dev", "developer").json()
    assert (got["subject"], got["label"]) == (pid("dev"), "github:dev")
    assert grants(w) == [(pid("max"), "maintainer"), (pid("dev"), "developer")]
    assert "maintainer" not in json.dumps(me(login(w, "dev")).json()["roles"])


# ------------------------------------------------------------------ 2. invitations
def invite(b, role="viewer", **kw) -> str:
    r = b.post("/access/invites", json={"role": role, "project": "fw", **kw})
    assert r.status_code == 201, r.text
    return r.json()["url"].split("#")[1]


def look(w, secret):
    return browser(w.d).post("/auth/invite", data={"secret": secret}, headers=ORIGIN)


def accept(w, secret, user=OUTSIDER, before_callback=lambda: None):
    from urllib.parse import urlsplit

    b = browser(w.d)
    w.idp.user = user
    r = b.post("/auth/invite/login", data={"secret": secret, "provider": "github"}, headers=ORIGIN)
    if r.status_code != 200:
        return b, r
    back = urlsplit(w.idp.approve(r.json()["url"]))
    before_callback()
    return b, b.get(f"{back.path}?{back.query}")


def test_a_maintainers_invitations(w):
    b, root = login(w, "max"), login(w, "ada")
    secret = invite(b, note="Sam")
    invite(root, "maintainer", note="secret plan")
    root.post("/access/invites", json={"role": "viewer", "project": "boot"})
    [mine] = b.get("/access/invites").json()
    assert (mine["role"], mine["note"], mine["works"], mine["problem"]) == (
        "viewer",
        "Sam",
        True,
        None,
    )
    listed = root.get("/access/invites").json()
    assert len(listed) == 3
    others = [i["id"] for i in listed if i["id"] != mine["id"]]
    said = {
        b.delete(f"/access/invites/{i}").json()["error"].replace(i, "X") for i in [*others, "nope"]
    }
    assert len(said) == 1 and len(w.file.read().invites) == 3
    assert accept(w, secret)[1].status_code == 302


def test_a_maintainers_guest_is_nobody_in_other_projects(w):
    """Letting an outsider in would otherwise show them each project everyone may view."""
    with w.file.change(config_admins=True) as data:
        data.grants += [Grant(subject="*", role="viewer", project=p, **BY) for p in ("fw", "boot")]
    b, r = accept(w, invite(login(w, "max"), "developer"))
    assert r.status_code == 302 and me(b).json()["roles"] == ["developer:fw"]
    assert me(login(w, "dev")).json()["roles"] == ["viewer:boot", "viewer:fw"]
    # an admin's invitation lets them in for good
    b, r = accept(w, invite(login(w, "ada")))
    assert r.status_code == 302 and me(b).json()["roles"] == ["viewer:boot", "developer:fw"]


LOSE = {
    "role": "github:max can no longer make anyone viewer of fw",
    "suspended": "github:max is suspended",
    "forgotten": "github:max hasn't logged in for a long time",
    "not_allowed": "github:max may no longer log in",
}


def lose(w, how):
    if how == "forgotten":
        from hillab.service.auth.people import person_t

        with w.d.index.engine.begin() as c:
            c.execute(person_t.delete().where(person_t.c.id == pid("max")))
        return
    if how == "not_allowed":
        w.d.config.auth.providers[0].allow.orgs = ["elsewhere"]
        return
    with w.file.change(config_admins=True) as data:
        if how == "role":
            g = next(g for g in data.grants if g.subject == pid("max"))
            data.grants[data.grants.index(g)] = g.model_copy(update={"role": "developer"})
        else:
            data.suspended.append(Suspension(person_id=pid("max"), label="github:max", **BY))


@pytest.mark.parametrize("how", LOSE)
@pytest.mark.parametrize("when", ["before", "during the login"])
def test_an_invitation_dies_with_its_makers_rights(w, how, when):
    secret, root = invite(login(w, "max")), login(w, "ada")
    if when == "before":
        lose(w, how)
        assert look(w, secret).status_code == 404
        assert accept(w, secret)[1].status_code == 404
    else:
        assert accept(w, secret, before_callback=lambda: lose(w, how))[1].status_code in (403, 404)
    data = w.file.read()
    assert data.admitted == [] and len(data.invites) == 1
    if how != "not_allowed":  # nobody may log in then, root either
        [i] = root.get("/access/invites").json()
        assert i["works"] is False and i["problem"] == LOSE[how]


def test_a_demoted_admins_and_a_revoked_or_expired_tokens_invitations_die(w, monkeypatch):
    with w.file.change(config_admins=True) as data:
        data.grants.append(Grant(subject=pid("zoe"), role="admin", **BY))
    by_zoe = invite(login(w, "zoe"), "maintainer")
    entry, secret = w.store.create("ci", ["admin"])
    _short, short_secret = w.store.create("short", ["admin"], expires_in=timedelta(days=1))
    by_token, by_short = (invite(bearer(w, s), "maintainer") for s in (secret, short_secret))
    assert look(w, by_zoe).status_code == look(w, by_token).status_code == 200
    with w.file.change(config_admins=True) as data:
        data.grants[:] = [g for g in data.grants if g.role != "admin"]
    w.store.revoke(entry.id)
    later = tokens_mod.utcnow() + timedelta(days=2)
    monkeypatch.setattr(tokens_mod, "utcnow", lambda: later)
    for s in (by_zoe, by_token, by_short):
        assert look(w, s).status_code == 404 and accept(w, s)[1].status_code == 404
    said = {i["problem"] for i in login(w, "ada").get("/access/invites").json()}
    assert said == {
        "github:zoe no longer has a role",
        "the token 'ci' was revoked",
        "the token 'short' has expired",
    }


def test_a_maintainer_isnt_told_what_became_of_another(w):
    with w.file.change(config_admins=True) as data:
        data.grants.append(Grant(subject=pid("zoe"), role="maintainer", project="fw", **BY))
    invite(login(w, "max"))
    lose(w, "suspended")
    [i] = login(w, "zoe").get("/access/invites").json()
    assert i["works"] is False and "suspended" not in i["problem"]


# ------------------------------------------------------------------ 3. personal tokens
def mint(b, *scopes, name="laptop", **kw):
    r = b.post(
        "/auth/tokens",
        json={"name": name, "scopes": list(scopes) or ["read", "submit", "lab"], **kw},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_make_list_use_and_revoke_a_personal_token(w):
    b = login(w, "max")
    with audit.capture() as events:
        made = mint(b, "read", "submit")
        t = bearer(w, made["secret"])
        r = t.post("/submit", json={"repo": "https://example.com/acme/fw.git", "ref": "main"})
        assert r.status_code == 201, r.text
    submitted = next(e for e in events if e["kind"] == "run.submitted")
    assert submitted["actor"] == {
        "kind": "person",
        "id": pid("max"),
        "name": "github:max",
        "with_token": {"id": made["id"], "name": "laptop"},
    }
    assert made["secret"] not in json.dumps(events)
    days = (
        tokens_mod.datetime.fromisoformat(made["expires_at"])
        - tokens_mod.datetime.fromisoformat(made["created_at"])
    ).days
    assert days == 90
    [listed] = b.get("/auth/tokens").json()
    assert listed["id"] == made["id"] and listed["last_used_at"] and "secret" not in listed
    # another person sees none of it, and can't revoke it
    dev = login(w, "dev")
    assert dev.get("/auth/tokens").json() == []
    assert dev.delete(f"/auth/tokens/{made['id']}").status_code == 404
    assert t.get("/runs").status_code == 200
    # an admin sees it, and whose it is
    [seen] = login(w, "ada").get("/tokens").json()
    assert seen["owner"] == {"name": "github:max", "id": pid("max")}
    assert b.delete(f"/auth/tokens/{made['id']}").json() == {"ok": True}
    assert t.get("/runs").status_code == 401


@pytest.mark.parametrize(
    "extra",
    [
        {"scopes": ["admin"]},
        {"scopes": ["read", "agent"]},
        {"scopes": []},
        {"expires_in_days": 366},
        {"expires_in_days": 0},
        {"expires_in_days": None},
        {"owner": {"id": "github:id/1", "name": "x"}},
        {"projects": ["boot"]},
        {"labs": ["attic"]},
        {"name": "a\nb"},
    ],
)
def test_personal_tokens_that_cant_be_made(w, extra):
    body = {"name": "x", "scopes": ["read"], **extra}
    r = login(w, "max").post("/auth/tokens", json=body)
    assert r.status_code == 422 and r.json()["error"], r.text
    assert w.store.list() == []


def test_making_one_needs_a_fresh_login_of_a_person_with_a_role(w, clock):  # noqa: F811
    body = {"name": "x", "scopes": ["read"]}
    assert login(w, "zoe").post("/auth/tokens", json=body).status_code == 403  # no role
    _, machine = w.store.create("ops", ["admin"])
    assert bearer(w, machine).post("/auth/tokens", json=body).status_code == 403
    b = login(w, "max")
    clock[0] += 3700
    assert b.post("/auth/tokens", json=body).status_code == 401
    assert [t.name for t in w.store.list()] == ["ops"]


@pytest.mark.parametrize("who", ["ada", "max"])
def test_a_stolen_personal_token_cant_do_what_needs_a_login(w, who):
    """Whatever its owner may do, an admin included, and however fresh their login is."""
    b = login(w, who)
    t = bearer(w, mint(b)["secret"])
    before = w.file.path.read_bytes(), len(w.store.list())
    calls = [
        ("GET", "/access", None),
        ("POST", "/access/grants", {"subject": "github:mal", "role": "viewer", "project": "fw"}),
        ("POST", "/access/preview", {"subject": "github:mal", "role": "viewer", "project": "fw"}),
        ("POST", "/access/invites", {"role": "viewer", "project": "fw"}),
        ("POST", f"/access/people/{in_path('dev')}/suspend", {}),
        ("GET", "/auth/people", None),
        ("GET", "/auth/sessions", None),
        ("DELETE", "/auth/sessions/s_1", None),
        ("GET", "/auth/tokens", None),
        ("POST", "/auth/tokens", {"name": "more", "scopes": ["read"]}),
        ("GET", "/tokens", None),
        ("POST", "/tokens", {"name": "more", "scopes": ["read"]}),
        ("POST", "/approvals", {"commit": "a" * 40}),
        ("POST", "/runs/run_1/override", {"reason": "x"}),
        ("GET", "/audit", None),
        ("GET", "/secrets", None),
        ("PUT", "/secrets/fw/KEY", {"value": "v", "refs": ["refs/heads/main"]}),
        ("GET", "/store", None),
        ("POST", "/agents/register", {"name": "x", "url": "http://x", "stations": []}),
        ("POST", "/shutdown", None),
    ]
    for method, path, body in calls:
        r = t.request(method, path, json=body)
        assert r.status_code == 403 or (r.status_code == 404 and path == "/secrets"), (path, r.text)
    # nor turn into a session, or the whole report
    assert t.post("/auth/logout").status_code == 401
    assert t.post("/report/session").status_code == 403
    assert t.get("/report/").status_code == 403
    assert (w.file.path.read_bytes(), len(w.store.list())) == before


def test_no_action_that_needs_a_login_ever_passes_the_policy(w):
    entry, _ = w.store.create(
        "x",
        ["read", "submit", "lab"],
        personal=True,
        expires_in=timedelta(days=1),
        by=Principal(kind="person", id=pid("ada"), name="github:ada"),
    )
    # as if the file had been given more by hand
    entry.scopes = ["read", "submit", "lab", "agent", "admin"]
    owner = Principal(kind="person", id=pid("ada"), name="github:ada", roles=("admin",))
    p = policy.personal(entry, owner, ["bench"], w.d.config)
    assert "admin" not in p.roles and not policy.is_admin(p) and not policy.reads_everything(p)
    allowed = {a for a in policy.ACTION_SCOPE if policy.may(p, a, config=w.d.config)}
    assert allowed == {"read", "submit", "rerun", "lease", "station.operate"}
    for action in policy.FRESH:
        with pytest.raises(policy.Forbidden):
            policy.check(p, action, project="fw", config=w.d.config)
        with pytest.raises(policy.Forbidden):
            policy._fresh(p, action, w.d.config)
    # and as a plain token it is nothing at all
    from hillab.principal import from_token

    bare = from_token(entry)
    assert not any(policy.may(bare, a) for a in policy.ACTION_SCOPE)


OWNERS = {
    "admin": ("admin",),
    "maintainer": ("maintainer:fw", "viewer:boot"),
    "developer and lab-admin": ("developer:fw", "lab-admin:attic"),
    "viewer": ("viewer:fw",),
}
LIMITS = [
    {},
    {"projects": ["fw"]},
    {"projects": ["boot"]},
    {"projects": []},
    {"labs": ["bench"]},
    {"labs": ["attic"]},
    {"labs": ["bench"], "projects": ["fw"]},
    {"labs": ["attic"], "projects": ["fw"]},
]


@pytest.mark.parametrize("owner", OWNERS)
@pytest.mark.parametrize("limit", LIMITS, ids=str)
@pytest.mark.parametrize(
    "scopes", [["read"], ["submit"], ["lab"], ["read", "submit", "lab"]], ids=str
)
def test_its_rights_are_never_more_than_its_owners_or_a_machine_tokens(w, owner, limit, scopes):
    """Every action everywhere: allowed only if the owner may, and if a machine token with the
    same scopes, labs and projects may."""
    from hillab.api.tokens import CreatedBy, TokenEntry
    from hillab.principal import from_token

    cfg = w.d.config
    entry = TokenEntry(id="t", name="t", scopes=scopes, sha256="", created_at="", **limit)
    machine = from_token(entry)
    person = Principal(
        kind="person",
        id="github:id/9",
        name="github:x",
        roles=OWNERS[owner],
        labs=tuple(r[10:] for r in OWNERS[owner] if r.startswith("lab-admin:")),
    )
    mine = entry.model_copy(update={"owner": CreatedBy(id="github:id/9", name="github:x")})
    p = policy.personal(mine, person, ["bench", "attic"], cfg)
    U = policy.UNSET
    for action in policy.ACTION_SCOPE:
        for project in (U, None, "fw", "boot"):
            for lab in (U, "bench", "attic"):
                if policy.may(p, action, project, lab, config=cfg):
                    where = (action, project, lab)
                    assert policy.may(person, action, project, lab, config=cfg), where
                    assert policy.may(machine, action, project, lab, config=cfg), where
        seen = policy.visible(p, action, config=cfg)
        assert seen.projects is not None and seen.labs is not None
    for lab in ("bench", "attic"):
        if policy.lab_jobs(p, lab):
            assert "admin" in person.roles or policy.lab_jobs(person, lab)
            assert policy.restricted(machine) is False or policy.lab_jobs(machine, lab)


def test_it_follows_its_owners_roles_at_once(w):
    b = login(w, "max")
    t = bearer(w, mint(b)["secret"])
    submit = {"repo": "https://example.com/acme/fw.git", "ref": "main"}
    assert t.post("/submit", json=submit).status_code == 201
    save(w.home, given({"fw": {"viewer": [pid("max")]}}))
    assert t.post("/submit", json=submit).status_code == 403
    assert t.get("/runs").status_code == 200
    assert me(t).json()["roles"] == ["viewer:fw"] and me(t).json()["token"]["name"] == "laptop"


@pytest.mark.parametrize(
    ("how", "why"),
    [
        ("suspended", "is suspended"),
        ("no_role", "no longer has a role"),
        ("not_allowed", "may no longer log in"),
        ("login_too_old", "hasn't logged in for 30 days"),
        ("forgotten", "hasn't logged in for a long time"),
    ],
)
def test_when_it_stops_the_401_says_why(w, clock, how, why):  # noqa: F811
    t = bearer(w, mint(login(w, "max"))["secret"])
    assert t.get("/runs").status_code == 200
    if how == "no_role":
        save(w.home, given())
    elif how == "login_too_old":
        clock[0] += 31 * 86400
    else:
        lose(w, how)
    used = w.store.list()[0].last_used_at
    for r in (t.get("/runs"), me(t)):
        assert r.status_code == 401 and why in r.json()["error"], r.text
        assert "laptop" in r.json()["error"]
    assert w.store.list()[0].last_used_at == used
    assert browser(w.d).get("/runs", headers={"Authorization": "Bearer hlt_x"}).json() == {
        "error": "a valid token is required (Authorization: Bearer ...)"
    }
    if how == "login_too_old":  # logging in is what brings it back
        login(w, "max")
        assert t.get("/runs").status_code == 200


def test_an_access_file_that_cant_be_read_stops_it(w):
    t = bearer(w, mint(login(w, "max"))["secret"])
    w.file.path.write_text("{")
    assert t.get("/runs").status_code == 503


def test_its_stream_ends_when_it_would_be_refused(w, clock):  # noqa: F811
    from hillab.service.auth import standing

    for how in ("revoked", "suspended", "role", "old"):
        save(w.home, given({"fw": {"maintainer": [pid("max")]}}))
        made = mint(login(w, "max"), name=how)
        p = standing.identify(w.d.sessions, made["secret"], [])
        assert p is not None and w.d.sessions.still(p)
        if how == "revoked":
            w.store.revoke(made["id"])
        elif how == "old":
            clock[0] += 31 * 86400
        else:
            lose(w, how)
        assert not w.d.sessions.still(p), how
        with w.file.change(config_admins=True) as data:
            data.suspended.clear()


def test_suspended_while_making_one_makes_none(w, monkeypatch):
    b = login(w, "max")
    real = policy.may

    def late(p, action, *a, **kw):
        if action == "read" and not w.file.read().suspended:  # after need(), before the file
            lose(w, "suspended")
        return real(p, action, *a, **kw)

    monkeypatch.setattr(policy, "may", late)
    r = b.post("/auth/tokens", json={"name": "x", "scopes": ["read"], "projects": ["fw"]})
    assert r.status_code == 403 and w.store.list() == []


def test_a_personal_token_named_after_an_agents_changes_nothing(w):
    from hillab.remote.registry import find_token

    agent, _ = w.store.create("agent-1", ["agent"])
    made = mint(login(w, "max"), name="agent-1")
    assert find_token(w.store.list(), "agent-1").id == agent.id
    assert [t.id for t in w.store.revoke("agent-1")] == [agent.id]
    assert [t.id for t in w.store.list()] == [made["id"]]


def test_a_person_has_a_limited_number(w, monkeypatch):
    monkeypatch.setattr(tokens_mod, "MAX_PERSONAL", 2)
    b = login(w, "max")
    mint(b)
    mint(b)
    r = b.post("/auth/tokens", json={"name": "x", "scopes": ["read"]})
    assert r.status_code == 422 and "revoke one" in r.json()["error"]
    mint(login(w, "dev"))


def test_without_login_configured_it_is_refused(w, monkeypatch):
    secret = mint(login(w, "max"))["secret"]
    monkeypatch.setattr(plugins, "identify", lambda *a: None)
    r = bearer(w, secret).get("/runs")
    assert r.status_code == 401 and "nobody can log in" in r.json()["error"]


def test_one_without_an_expiry_has_expired(w):
    made = mint(login(w, "max"))
    data = json.loads(w.home.tokens.read_text())
    data["tokens"][0]["expires_at"] = None
    w.home.tokens.write_text(json.dumps(data))
    assert bearer(w, made["secret"]).get("/runs").status_code == 401


# ------------------------------------------------------------------ 4. what they leave behind
@pytest.fixture
def left(w):
    """zoe, an admin, made a token, which made another; and has a personal one."""
    with w.file.change(config_admins=True) as data:
        data.grants.append(Grant(subject=pid("zoe"), role="admin", **BY))
    b = login(w, "zoe")
    first = b.post("/tokens", json={"name": "ci", "scopes": ["admin"]}).json()
    second = (
        bearer(w, first["secret"]).post("/tokens", json={"name": "sub", "scopes": ["read"]}).json()
    )
    mine = mint(b)
    w.store.create("unrelated", ["read"])
    return SimpleNamespace(first=first, second=second, mine=mine)


def names(tokens):
    return sorted(t["name"] for t in tokens)


def test_suspending_says_which_tokens_still_work(w, left):
    root, path = login(w, "ada"), f"/access/people/{in_path('zoe')}/suspend"
    before = w.file.path.read_bytes()
    with audit.capture() as events:
        r = root.post(path, json={"dry_run": True, "revoke_tokens": True})
    assert events == [] and w.file.path.read_bytes() == before and len(w.store.list()) == 4
    got = r.json()
    assert got["dry_run"] is True and got["sessions_ended"] == 1
    assert names(got["tokens"]) == ["ci", "sub"] and names(got["paused_tokens"]) == ["laptop"]
    assert set(got["tokens"][0]) == {"id", "name", "last_used_at", "expires_at"}
    assert got["tokens"][0]["last_used_at"]

    got = root.post(path).json()
    assert names(got["tokens"]) == ["ci", "sub"] and got["tokens_revoked"] == []
    assert bearer(w, left.first["secret"]).get("/runs").status_code == 200
    assert bearer(w, left.mine["secret"]).get("/runs").status_code == 401

    with audit.capture() as events:
        got = root.post(path, json={"revoke_tokens": True}).json()
    assert names(got["tokens_revoked"]) == ["ci", "laptop", "sub"] and got["tokens"] == []
    assert [e["kind"] for e in events] == ["token.revoked"] * 3 + ["access.suspended"]
    assert bearer(w, left.second["secret"]).get("/runs").status_code == 401
    assert [t.name for t in w.store.list()] == ["unrelated"]


def test_a_suspension_counts_expired_tokens_as_its_dry_run_did(w, left):
    """What it says it would revoke is what it revokes, those that had expired included."""
    with w.store._change() as data:
        gone = next(t for t in data.tokens if t.id == left.second["id"])
        gone.expires_at = "2020-01-01T00:00:00+00:00"
    root, path = login(w, "ada"), f"/access/people/{in_path('zoe')}/suspend"
    would = root.post(path, json={"dry_run": True}).json()
    assert names(would["expired_tokens"]) == ["sub"] and names(would["tokens"]) == ["ci"]
    counted = [t["id"] for k in ("tokens", "paused_tokens", "expired_tokens") for t in would[k]]
    did = root.post(path, json={"revoke_tokens": True}).json()
    assert sorted(t["id"] for t in did["tokens_revoked"]) == sorted(counted)
    assert did["tokens"] == did["paused_tokens"] == did["expired_tokens"] == []


def test_taking_away_a_teams_role_names_who_it_changes(w):
    by: dict[str, Any] = {**BY, "project": "fw"}
    with w.file.change(config_admins=True) as data:
        team = Grant(subject="github:@acme/fw", role="maintainer", **by)
        data.grants.append(team)
    for who in ("dev", "zoe"):
        login(w, who)
    root, path = login(w, "ada"), f"/access/grants/{team.id}"
    before = w.file.path.read_bytes()
    got = root.delete(path, params={"dry_run": True}).json()["people"]
    zoe = {"id": pid("zoe"), "person": "github:zoe", "was": "maintainer"}
    assert got == [zoe | {"now": None}]  # not dev, who isn't in the team, nor ada, an admin
    assert w.file.path.read_bytes() == before
    with w.file.change(config_admins=True) as data:
        own = Grant(subject=pid("zoe"), role="viewer", **by)
        data.grants.append(own)
    got = root.delete(path, params={"dry_run": True}).json()["people"]
    assert got == [zoe | {"now": "viewer"}]
    # for a person's own role the list is empty, and a maintainer isn't told of others' roles
    r = root.delete(f"/access/grants/{own.id}", params={"dry_run": True}).json()
    assert r["people"] == []
    r = login(w, "max").delete(f"/access/grants/{own.id}", params={"dry_run": True})
    assert r.json()["people"] is None


def test_taking_away_the_last_admin_role_says_so_too(w, left):
    with w.file.change(config_admins=True) as data:
        data.grants.append(Grant(subject="github:@acme/fw", role="admin", **BY))
    root = login(w, "ada")
    own, team = (g for g in root.get("/access").json()["grants"] if g["role"] == "admin")
    # still an admin through the team
    assert root.delete(f"/access/grants/{own['id']}").json()["tokens"] == []
    before = w.file.path.read_bytes()
    r = root.delete(f"/access/grants/{team['id']}", params={"dry_run": True}).json()
    assert r["dry_run"] is True and names(r["tokens"]) == ["ci", "sub"]
    assert w.file.path.read_bytes() == before
    assert names(root.delete(f"/access/grants/{team['id']}").json()["tokens"]) == ["ci", "sub"]


def test_two_grants_of_one_person_go_together(w, left):
    """An admin by their login and by their id: neither alone ends it, so taking one says that
    nothing of theirs is left behind. Judged once both are gone."""
    with w.file.change(config_admins=True) as data:
        data.grants.append(Grant(subject="github:zoe", role="admin", **BY))
    root = login(w, "ada")
    one, two = (g["id"] for g in root.get("/access").json()["grants"] if g["role"] == "admin")
    alone = root.delete(f"/access/grants/{one}", params={"dry_run": True}).json()
    assert alone["tokens"] == [] and len(alone["still"]) == 1
    both = {"also": [two]}
    r = root.delete(f"/access/grants/{one}", params={**both, "dry_run": True}).json()
    assert names(r["tokens"]) == ["ci", "sub"] and r["still"] == []
    # one of them gone meanwhile: the other stays too
    r = root.delete(f"/access/grants/{one}", params={"also": [two, "no-such"]})
    assert r.status_code == 404 and {one, two} <= {g.id for g in w.file.read().grants}
    with audit.capture() as events:
        r = root.delete(f"/access/grants/{one}", params=both).json()
    assert names(r["tokens"]) == ["ci", "sub"] and r["still"] == []
    assert [e["kind"] for e in events] == ["access.removed"] * 2
    assert not {one, two} & {g.id for g in w.file.read().grants}


def test_also_is_checked_as_the_grant_itself_is(w):
    by: dict[str, Any] = {**BY, "project": "fw"}
    with w.file.change(config_admins=True) as data:
        ok, higher = (Grant(subject=pid("dev"), role=r, **by) for r in ("viewer", "maintainer"))
        data.grants += [ok, higher]
        elsewhere = next(g for g in data.grants if g.project == "boot")
    before = w.file.path.read_bytes()
    path = f"/access/grants/{ok.id}"
    assert login(w, "max").delete(path, params={"also": [higher.id]}).status_code == 403
    r = login(w, "ada").delete(path, params={"also": [elsewhere.id]})
    assert r.status_code == 422 and r.json()["code"] == "bad_place"
    assert w.file.path.read_bytes() == before


def test_a_dry_run_refuses_what_the_change_would(w):
    w.d.config.auth.admins = []
    save(w.home, given(admins=[pid("zoe")]))
    b = login(w, "zoe")
    [g] = w.file.read().grants
    r = b.delete(f"/access/grants/{g.id}", params={"dry_run": True})
    assert r.status_code == 409 and r.json()["code"] == "last_admin"
    r = b.post(f"/access/people/{in_path('zoe')}/suspend", json={"dry_run": True})
    assert r.status_code == 409 and w.file.read().suspended == []


def test_a_damaged_tokens_file_doesnt_hide_a_suspension(w, left):
    root = login(w, "ada")
    w.home.tokens.write_text('{"tokens": [{"sha256": "abc123"}]}')
    r = root.post(f"/access/people/{in_path('zoe')}/suspend", json={"revoke_tokens": True})
    assert r.status_code == 503 and r.json()["code"] == "tokens_unreadable"
    assert "is suspended" in r.json()["error"] and "abc123" not in r.text
    assert w.file.read().suspension(pid("zoe")) is not None


def test_revoking_a_token_dry(w, left):
    root = login(w, "ada")
    r = root.delete(f"/tokens/{left.first['id']}", params={"dry_run": True}).json()
    assert r["dry_run"] is True and names(r["also"]) == ["sub"] and len(w.store.list()) == 4
    r = root.delete(f"/tokens/{left.first['id']}").json()
    assert r["also_revoked"] == [left.second["id"]] and len(w.store.list()) == 2


# ------------------------------------------------------------------ the commands
def hil(*args, code=0, **kw):
    r = CliRunner().invoke(cli, [str(a) for a in args], **kw)
    assert r.exit_code == code, r.output
    return r.output


def test_hil_token_revoke_asks_in_a_terminal(home, monkeypatch):
    from hillab.cli import token as token_cli
    from hillab.principal import from_token

    store = TokenRegistry(home.tokens)

    def two():
        first, _ = store.create("ci", ["admin"])
        store.create("sub", ["read"], by=from_token(first))
        return first.id

    args = ("token", "revoke", "--home", home.root)
    ref = two()
    out = hil(*args, ref, "--dry-run")
    assert "ci" in out and "sub" in out and len(store.list()) == 2
    # no terminal: as before
    hil(*args, ref)
    assert store.list() == []

    monkeypatch.setattr(token_cli, "_terminal", lambda: True)
    ref = two()
    assert "Nothing was revoked" in hil(*args, ref, code=1, input="n\n")
    assert len(store.list()) == 2
    hil(*args, ref, "--yes")
    assert store.list() == []
    hil(*args, two(), input="y\n")
    assert store.list() == []
    one, _ = store.create("one", ["read"])
    hil(*args, one.id)  # just the one named: nothing to ask


def test_hil_token_wont_write_as_root(home, monkeypatch):
    import os

    if os.getuid() == 0:
        pytest.skip("runs as root")
    home.ensure()
    home.ensure_store_id()
    entry, _ = TokenRegistry(home.tokens).create("ci", ["read"])
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    for args in (("create", "x", "-s", "read"), ("revoke", entry.id)):
        assert "belongs to user" in hil("token", *args, "--home", home.root, code=2)
    assert "ci" in hil("token", "list", "--home", home.root)


def test_hil_token_with_a_url(w, monkeypatch):
    """The commands against the real routes, through the test client."""
    from hillab.sched import client as client_mod

    b = login(w, "max")
    sent = []

    def request(self, method, path, body=None, timeout=60):
        sent.append(self.token)
        r = b.request(method, path, json=body)
        if r.status_code >= 400:
            raise client_mod.DaemonError(r.json()["error"])
        return r.json()

    monkeypatch.setattr(client_mod.DaemonClient, "_request", request)
    monkeypatch.setenv("HILLAB_TOKEN", "hlt_machine")
    monkeypatch.setattr(plugins, "stored_credential", lambda url: None)
    assert "hil login" in hil("token", "list", "--url", PUBLIC, code=2)
    monkeypatch.setattr(plugins, "stored_credential", lambda url: "hlsess_x")

    out = hil("token", "create", "laptop", "-s", "read", "--url", PUBLIC, "--expires", "7d")
    secret = next(x for x in out.splitlines() if x.startswith("hlt_"))
    assert bearer(w, secret).get("/runs").status_code == 200
    [t] = w.store.list()
    assert t.owner is not None and t.id in hil("token", "list", "--url", PUBLIC)
    for bad in ("never", "12h"):
        hil("token", "create", "x", "-s", "read", "--url", PUBLIC, "--expires", bad, code=2)
    hil("token", "create", "x", "-s", "admin", "--url", PUBLIC, code=1)
    hil("token", "revoke", t.id, "--url", PUBLIC)
    assert w.store.list() == [] and set(sent) == {"hlsess_x"}


def test_hil_access_suspend_and_revoke_name_the_tokens(w, left):
    (w.home.root / "config.yaml").write_text(
        json.dumps(w.d.config.model_dump(mode="json", exclude_unset=True, by_alias=True))
    )
    at = ("--home", w.home.root)
    out = hil("access", "suspend", "github:zoe", "--dry-run", *at)
    assert left.first["id"] in out and left.second["id"] in out and "would suspend" in out
    assert w.file.read().suspended == []
    out = hil("access", "suspend", "github:zoe", *at)
    assert left.first["id"] in out and "--revoke-tokens" in out and "personal token" in out
    out = hil("access", "suspend", "github:zoe", "--revoke-tokens", *at)
    assert "Revoked" in out and [t.name for t in w.store.list()] == ["unrelated"]
    with w.file.change(config_admins=True) as data:
        data.suspended.clear()
    made = login(w, "zoe").post("/tokens", json={"name": "later", "scopes": ["read"]}).json()
    assert made["id"] in hil("access", "revoke", "github:zoe", *at)
