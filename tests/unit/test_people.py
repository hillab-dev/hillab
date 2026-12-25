"""The people who have logged in and their roles: ``GET /auth/people`` (decision 0041)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from hillab import audit
from hillab.api.tokens import TokenRegistry
from hillab.home import AllowConfig, RepoConfig
from hillab.service.auth import oidc
from hillab.service.auth.people import person_t
from hillab.service.auth.sessions import session_t
from tests.helpers.access import given, save
from tests.unit.test_login import (  # noqa: F401  (fixtures)
    auth_config,
    browser,
    clock,
    idp,
    provider_cfg,
    started,
    web_login,
)

pytestmark = [pytest.mark.posix_only, pytest.mark.plugin("auth")]

FW = "https://github.com/acme/fw"
DAY = 86400
ACCESS = given(
    {"fw": {"maintainer": ["github:@acme/fw", "github:zoe"], "viewer": ["github:alice", "*"]}}
)


@pytest.fixture(autouse=True)
def access(home):
    return save(home, ACCESS)


def with_roles(idp, **auth):  # noqa: F811
    cfg = auth_config(idp, provider_cfg(idp, "github"))
    assert cfg.auth is not None
    return cfg.model_copy(
        update={
            "auth": cfg.auth.model_copy(update=auth),
            "repos": [RepoConfig(url=FW)],
        }
    )


@pytest.fixture
def ops(home):
    _, secret = TokenRegistry(home.tokens).create("ops", ["admin"])
    return {"Authorization": f"Bearer {secret}"}


def people(d, headers):
    r = browser(d).get("/auth/people", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def rows(d, table=person_t):
    with d.index.engine.connect() as c:
        return [dict(r) for r in c.execute(select(table)).mappings()]


def test_a_person_their_roles_and_where_they_come_from(started, idp, ops):  # noqa: F811
    d = started(with_roles(idp))
    web_login(browser(d), idp)
    r = browser(d).get("/auth/people", headers=ops)
    assert r.headers["cache-control"] == "no-store"
    assert "alice@acme.example" not in r.text, "an email is never shown"
    got = r.json()
    (alice,) = got["people"]
    assert alice["person"] == "github:alice" and alice["id"] == "github:id/583231"
    assert alice["sessions"] == 1 and alice["may_log_in"] is True
    assert alice["first_login_at"] == alice["last_login_at"]
    assert alice["roles"] == [
        {
            "role": "maintainer",
            "project": "fw",
            "lab": None,
            "from": [
                {
                    "grant": ACCESS.grants[0].id,
                    "path": None,
                    "subject": "github:@acme/fw",
                    "group": True,
                    "by": "root",
                    "at": ACCESS.grants[0].at,
                }
            ],
        }
    ]
    assert got["unmatched"] == [
        {"grant": ACCESS.grants[1].id, "path": None, "subject": "github:zoe"}
    ]
    assert (alice["state"], alice["suspension"], alice["config_admin"]) == ("active", None, False)


def test_a_person_stays_when_their_sessions_are_gone(started, idp, ops, clock):  # noqa: F811
    d = started(with_roles(idp))
    web_login(browser(d), idp)
    first = people(d, ops)["people"][0]
    clock[0] += 3 * DAY
    (alice,) = people(d, ops)["people"]
    assert rows(d, session_t) == [] and alice["sessions"] == 0
    assert alice["last_login_at"] == first["last_login_at"]
    assert alice["roles"] == first["roles"]
    # a new login brings them up to date: the same row, today's teams
    idp.user.teams, idp.user.name = [], "Alice B"
    web_login(browser(d), idp)
    (alice,) = people(d, ops)["people"]
    assert alice["name"] == "Alice B" and alice["first_login_at"] == first["first_login_at"]
    assert alice["last_login_at"] > first["last_login_at"]
    assert [r["role"] for r in alice["roles"]] == ["viewer"]


def test_an_older_logins_command_line_session_doesnt_replace_newer_teams(
    started,  # noqa: F811
    idp,  # noqa: F811
    clock,  # noqa: F811
):
    d = started(with_roles(idp))
    web_login(browser(d), idp)
    (old,) = rows(d)
    clock[0] += 60
    idp.user.teams = []
    web_login(browser(d), idp)
    (new,) = rows(d)
    ident = oidc.Identity("github", old["subject"], "alice", groups=frozenset({("acme/fw", "200")}))
    d.sessions.create(
        ident, kind="cli", client_addr="", client_agent="", authenticated_at=old["last_login_at"]
    )
    assert rows(d) == [new]


def test_people_are_forgotten_after_a_while(started, idp, ops, clock):  # noqa: F811
    d = started(with_roles(idp, people_keep_days=30))
    web_login(browser(d), idp)
    clock[0] += 29 * DAY
    assert len(people(d, ops)["people"]) == 1
    clock[0] += 2 * DAY
    assert people(d, ops)["people"] == [] and rows(d) == []


def test_zero_keeps_everyone(started, idp, ops, clock):  # noqa: F811
    d = started(with_roles(idp, people_keep_days=0))
    web_login(browser(d), idp)
    clock[0] += 5000 * DAY
    assert len(people(d, ops)["people"]) == 1


def test_someone_taken_off_the_allow_list_is_shown_as_such(started, idp, ops):  # noqa: F811
    d = started(with_roles(idp))
    web_login(browser(d), idp)
    d.config.auth.providers[0].allow = AllowConfig(users=["someone-else"])
    (alice,) = people(d, ops)["people"]
    assert alice["may_log_in"] is False and alice["sessions"] == 0
    d.config.auth.providers[0].name = "other"  # their provider is gone
    assert people(d, ops)["people"][0]["may_log_in"] is False


def test_looking_changes_nothing(started, idp, ops, home):  # noqa: F811
    d = started(with_roles(idp))
    web_login(browser(d), idp)
    pins = home.root / "auth" / "pins.json"
    # the names now belong to other ids: looking says so, and leaves pins and audit log alone
    pins.write_text(json.dumps({"github:@acme/fw": "1", "github:@acme": "2", "github:alice": "3"}))
    before = pins.read_bytes(), rows(d), rows(d, session_t)
    with audit.capture() as events:
        (alice,) = people(d, ops)["people"]
        assert browser(d).get("/auth/sessions", headers=ops).json() == []
    assert events == []
    assert (pins.read_bytes(), rows(d), rows(d, session_t)) == before
    assert alice["pinned_to_another"] == ["github:@acme/fw", "github:alice"]
    assert alice["may_log_in"] is False
    pins.write_text("{}")
    people(d, ops)
    assert pins.read_text() == "{}"


def test_only_admins_with_a_recent_login_may_look(started, idp, home, clock):  # noqa: F811
    d = started(with_roles(idp))
    b = browser(d)
    web_login(b, idp)  # a maintainer
    assert b.get("/auth/people").status_code == 403
    may = b.get("/me").json()["may"]
    assert may["sessions.manage"]["any"] is False
    assert may["audit.read"] == {"any": True, "projects": ["fw"], "labs": []}
    _, reader = TokenRegistry(home.tokens).create("r", ["read", "submit", "lab"])
    r = browser(d).get("/auth/people", headers={"Authorization": f"Bearer {reader}"})
    assert r.status_code == 403
    assert browser(d).get("/auth/people").status_code == 401
    d.config.auth.admins = ["github:alice"]
    assert b.get("/me").json()["may"]["sessions.manage"]["any"] is True
    (alice,) = b.get("/auth/people").json()["people"]
    assert [(r["role"], r["project"]) for r in alice["roles"]] == [("admin", None)]
    assert alice["config_admin"] is True
    assert alice["roles"][0]["from"][0]["path"] == "auth.admins[0]"
    clock[0] += 3601
    r = b.get("/auth/people")
    assert r.status_code == 401 and "log in again" in r.json()["error"]


def test_another_results_trees_people_are_dropped(started, idp):  # noqa: F811
    from hillab.service.auth.plugin import plugin

    d = started(with_roles(idp))
    web_login(browser(d), idp)
    plugin.index_foreign(d.index)
    assert rows(d) == [] and rows(d, session_t) == []


def test_a_rebuild_keeps_people(started, idp, home):  # noqa: F811
    from hillab.records.index import Index

    d = started(with_roles(idp))
    web_login(browser(d), idp)
    kept = rows(d)
    url = d.index.engine.url.render_as_string(hide_password=False)
    path = d.index.engine.url.database if url.startswith("sqlite") else url
    d.stop()
    index = Index.rebuild(path, home.results)
    with index.engine.connect() as c:
        assert [dict(r) for r in c.execute(select(person_t)).mappings()] == kept
