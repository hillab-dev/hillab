"""Managing access over the API (decision 0043): grants, previews, suspensions, and what a
suspension, an invitation or a broken access file does to logins and requests."""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hillab import audit
from hillab.api.app import create_app
from hillab.api.tokens import TokenRegistry
from hillab.audit import AuditUnavailable
from hillab.home import LabConfig, ProjectPolicy, RepoConfig, RolesConfig
from hillab.plugins import StartRefused
from hillab.sched.daemon import Daemon
from hillab.service.auth import oidc, people
from hillab.service.auth.access import AccessFile, Admission, Suspension
from hillab.service.auth.sessions import COOKIE, SessionTable
from tests.helpers.access import given, save
from tests.unit.test_login import (  # noqa: F401  (fixtures)
    auth_config,
    browser,
    clock,
    idp,
    me,
    provider_cfg,
    start_device,
    started,
    web_login,
    writes,
)

pytestmark = [pytest.mark.posix_only, pytest.mark.plugin("auth")]

ALICE = "github:id/583231"
IN_PATH = ALICE.replace("/", "~")


def cfg(idp, *, admins=(), fw_policy=None, allow=None):  # noqa: F811
    c = auth_config(
        idp,
        provider_cfg(idp, "github", **(allow or {})),
        provider_cfg(idp),
    )
    assert c.auth is not None
    return c.model_copy(
        update={
            "auth": c.auth.model_copy(update={"admins": list(admins)}),
            "repos": [
                RepoConfig(
                    url="https://github.com/acme/firmware", policy=fw_policy or ProjectPolicy()
                ),
                RepoConfig(url="https://github.com/acme/boot"),
            ],
            "labs": [
                LabConfig(id="bench", projects=["firmware"]),
                LabConfig(id="attic", projects=["boot"]),
            ],
        }
    )


@pytest.fixture
def ops(home):
    _, secret = TokenRegistry(home.tokens).create("ops", ["admin"])
    return {"Authorization": f"Bearer {secret}"}


def file(home) -> AccessFile:
    return AccessFile.at(home)


def login(d, idp):  # noqa: F811
    b = browser(d)
    assert web_login(b, idp, "github").status_code == 302
    return b


@contextmanager
def no_audit():
    """Required events can't be written, as on a full disk."""

    class Full:
        def write(self, event, required):
            if required:
                raise AuditUnavailable("disk full")

    with audit.installed(Full()):
        yield


# ------------------------------------------------------------------ grants
def test_a_grant_works_from_the_next_request_and_so_does_taking_it_away(started, idp, ops):  # noqa: F811
    d = started(cfg(idp))
    b, api = login(d, idp), browser(d)
    assert b.get("/runs").status_code == 403
    with audit.capture() as events:
        r = api.post(
            "/access/grants",
            json={"subject": ALICE, "role": "viewer", "project": "firmware"},
            headers=ops,
        )
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
    g = r.json()
    assert g["label"] == "github:alice" and g["by"] == "ops" and g["by_id"].startswith("token:")
    [e] = events
    assert (e["kind"], e["subject"]["id"], e["project"]) == ("access.granted", ALICE, "firmware")
    assert b.get("/runs").status_code == 200
    assert me(b).json()["roles"] == ["viewer:firmware"]

    # another role there replaces it
    body = {"subject": ALICE, "role": "developer", "project": "firmware"}
    new = api.post("/access/grants", json=body, headers=ops).json()
    got = api.get("/access", headers=ops).json()
    assert [(x["id"], x["role"], x["known"]) for x in got["grants"]] == [
        (new["id"], "developer", True)
    ]
    assert api.delete(f"/access/grants/{g['id']}", headers=ops).status_code == 404

    with audit.capture() as events:
        r = api.delete(f"/access/grants/{new['id']}", headers=ops)
    assert r.json() == {"ok": True, "still": [], "tokens": []} and [e["kind"] for e in events] == [
        "access.removed"
    ]
    assert b.get("/runs").status_code == 403
    r = api.delete(f"/access/grants/{new['id']}", headers=ops)
    assert r.status_code == 404 and r.json()["code"] == "no_grant"


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"subject": "alice", "role": "viewer", "project": "firmware"}, "bad_subject"),
        ({"subject": "github:a@b.example", "role": "viewer", "project": "boot"}, "bad_subject"),
        ({"subject": "gitlab:alice", "role": "viewer", "project": "firmware"}, "bad_subject"),
        # an OIDC login is a name people choose themselves
        ({"subject": "corp:alice", "role": "viewer", "project": "firmware"}, "unstable_login"),
        ({"subject": "*", "role": "developer", "project": "firmware"}, "bad_subject"),
        ({"subject": "*", "role": "admin"}, "bad_subject"),
        ({"subject": ALICE, "role": "viewer", "project": "nope"}, "unknown_project"),
        ({"subject": ALICE, "role": "lab-admin", "lab": "nope"}, "unknown_lab"),
        ({"subject": ALICE, "role": "viewer", "lab": "bench"}, "bad_place"),
        ({"subject": ALICE, "role": "admin", "project": "firmware"}, "bad_place"),
        ({"subject": ALICE, "role": "viewer"}, "bad_place"),
        ({"subject": ALICE, "role": "root"}, "invalid"),
        ({"subject": ALICE, "role": "viewer", "project": "boot", "by": "me"}, "invalid"),
    ],
)
def test_a_grant_that_makes_no_sense_is_refused(started, idp, ops, home, body, code):  # noqa: F811
    api = browser(started(cfg(idp)))
    for path in ("/access/grants", "/access/preview"):
        r = api.post(path, json=body, headers=ops)
        assert r.status_code == 422 and r.json()["code"] == code and r.json()["error"], r.text
    assert file(home).read().grants == []


def test_no_event_no_grant_but_taking_access_away_goes_ahead(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    b, api = login(d, idp), browser(d)
    old = save(home, given({"firmware": {"viewer": [ALICE]}})).grants[0]
    with no_audit():
        r = api.post("/access/grants", json={"subject": ALICE, "role": "admin"}, headers=ops)
        assert r.status_code == 503 and r.json()["code"] == "audit_unavailable"
        assert file(home).read().grants == [old]

        r = api.delete(f"/access/grants/{old.id}", headers=ops)
        assert r.status_code == 503 and r.json()["code"] == "not_recorded"
        assert file(home).read().grants == [] and b.get("/runs").status_code == 403

        r = api.post(f"/access/people/{IN_PATH}/suspend", headers=ops)
        assert r.status_code == 503 and r.json()["code"] == "not_recorded"
        assert r.json()["sessions_ended"] == 1 and me(b).status_code == 401

        # lifting a suspension gives access: not without its event
        r = api.post(f"/access/people/{IN_PATH}/restore", headers=ops)
        assert r.status_code == 503 and r.json()["code"] == "audit_unavailable"
        assert file(home).read().suspension(ALICE) is not None


def test_only_admins_with_a_recent_login(started, idp, home, clock):  # noqa: F811
    d = started(cfg(idp))
    b = login(d, idp)
    save(home, given({"firmware": {"maintainer": [ALICE]}}, labs={"bench": [ALICE]}))
    body = {"subject": ALICE, "role": "admin"}
    with audit.capture() as events:
        r = b.post("/access/grants", json=body, headers=writes(b))
        assert r.status_code == 403 and r.json()["code"] == "forbidden"
        assert b.post("/access/preview", json=body, headers=writes(b)).status_code == 403
        assert b.get("/access").json()["all"] is False  # a maintainer: test_delegation.py
    assert [(e["kind"], e["outcome"]) for e in events] == [("access.granted", "refused")]
    assert browser(d).get("/access").status_code == 401
    save(home, given(admins=[ALICE]))
    assert b.get("/access").status_code == 200
    assert b.post("/access/grants", json=body).status_code == 403  # no CSRF header
    clock[0] += 3601
    r = b.get("/access")
    assert r.status_code == 401 and "log in again" in r.json()["error"]


def test_the_socket_may_manage_access_too(started, idp):  # noqa: F811
    d = started(cfg(idp))
    socket = TestClient(create_app(d, tcp=False))
    body = {"subject": "github:alice", "role": "admin"}
    r = socket.post("/access/grants", json=body)
    assert r.status_code == 201 and r.json()["by_id"].startswith("local:")
    assert me(login(d, idp)).json()["roles"] == ["admin"]


def test_what_a_grant_can_be_for(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp, admins=["github:root"]))
    login(d, idp)
    save(home, given({"gone": {"viewer": ["*"]}}, labs={"bench": ["github:bob"], "old": [ALICE]}))
    got = browser(d).get("/access", headers=ops).json()
    assert [(g["project"] or g["lab"], g["known"]) for g in got["grants"]] == [
        ("gone", False),
        ("bench", True),
        ("old", False),
    ]
    assert got["projects"][0] == {
        "id": "firmware",
        "url": "https://github.com/acme/firmware",
        "policy": {"approve": ["maintainer"], "override": ["maintainer"], "self_approve": False},
    }
    assert got["labs"][0] == {"id": "bench", "projects": ["firmware"]}
    assert got["config_admins"] == [{"subject": "github:root", "path": "auth.admins[0]"}]
    assert got["groups"] == ["github:@acme", "github:@acme/fw"]


# ------------------------------------------------------------------ preview
def preview(d, ops, **body):
    r = browser(d).post("/access/preview", json=body, headers=ops)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_preview_follows_the_projects_policy(started, idp, ops):  # noqa: F811
    d = started(cfg(idp))
    got = preview(d, ops, subject="github:zoe", role="maintainer", project="firmware")
    assert "Approve forks' commits in firmware" in got["gains"]
    assert "Publish lab-blocked runs in firmware as passed" in got["gains"]
    assert "Lease stations in bench" in got["gains"]
    assert not [x for x in got["gains"] if "attic" in x or "boot" in x or "failed only" in x]
    assert got["loses"] == [] and got["replaces"] is None

    d.config = cfg(idp, fw_policy=ProjectPolicy(approve=["lab-admin"], override=["lab-admin"]))
    got = preview(d, ops, subject="github:zoe", role="maintainer", project="firmware")
    assert not [x for x in got["gains"] if x.startswith(("Approve", "Publish"))]
    got = preview(d, ops, subject="github:zoe", role="lab-admin", lab="bench")
    assert "Approve forks' commits in firmware" in got["gains"]
    only_here = "Publish lab-blocked runs in firmware as passed if they failed only in bench"
    assert only_here in got["gains"]
    assert "Drain, undrain and requalify stations in bench" in got["gains"]
    # not where another lab the project may use has another admin
    d.config.labs.append(LabConfig(id="public"))
    got = preview(d, ops, subject="github:zoe", role="lab-admin", lab="bench")
    assert "Approve forks' commits in firmware" not in got["gains"]


def test_a_preview_counts_what_the_person_can_do_already(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    login(d, idp)  # in the team acme/fw
    access = save(home, given({"firmware": {"maintainer": ["github:@acme/fw"], "viewer": [ALICE]}}))
    got = preview(d, ops, subject=ALICE, role="developer", project="firmware")
    assert (got["gains"], got["loses"]) == ([], []), "the team's role is higher"
    assert got["replaces"]["id"] == access.grants[1].id
    # by the login too, once someone has logged in with it
    got = preview(d, ops, subject="github:Alice", role="developer", project="firmware")
    assert got["gains"] == []
    # but nobody else has that team
    got = preview(d, ops, subject="github:zoe", role="developer", project="firmware")
    assert "Start and cancel runs in firmware" in got["gains"]

    save(home, given({"firmware": {"maintainer": [ALICE]}}))
    got = preview(d, ops, subject=ALICE, role="viewer", project="firmware")
    assert got["gains"] == [] and "Approve forks' commits in firmware" in got["loses"]
    assert "See runs, records and consoles in firmware" not in got["loses"]
    got = preview(d, ops, subject=ALICE, role="admin")
    assert got["gains"] == ["Do everything, in every project and lab, and manage people's access"]
    assert got["loses"] == []


def test_a_preview_changes_nothing(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    login(d, idp)
    save(home, given({"firmware": {"viewer": ["github:alice"]}}))
    pins = home.root / "auth" / "pins.json"
    before = file(home).path.read_bytes(), pins.read_bytes()
    with audit.capture() as events:
        preview(d, ops, subject="github:alice", role="maintainer", project="firmware")
        browser(d).get("/access", headers=ops)
        browser(d).get("/auth/people", headers=ops)
    assert events == [] and (file(home).path.read_bytes(), pins.read_bytes()) == before


FIRMWARE = {"project": "firmware"}


def test_lowering_someone_replaces_every_grant_that_names_them(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    access = save(
        home,
        given(
            {
                "firmware": {
                    "maintainer": ["github:Alice"],
                    "developer": [ALICE, "github:zoe"],
                    "viewer": ["*"],
                },
                "boot": {"maintainer": ["github:alice"]},
            }
        ),
    )
    b = login(d, idp)
    assert "maintainer:firmware" in me(b).json()["roles"]
    by_name, by_id = access.grants[0], access.grants[1]
    # by id or by login: they're one person
    for subject in (ALICE, "github:alice"):
        got = preview(d, ops, subject=subject, role="viewer", **FIRMWARE)
        assert [g["id"] for g in got["replaces_all"]] == [by_name.id, by_id.id]
        assert got["replaces"]["id"] == by_name.id and got["still"] == []
        assert "Approve forks' commits in firmware" in got["loses"]
    with audit.capture() as events:
        r = browser(d).post(
            "/access/grants",
            json={"subject": "github:alice", "role": "viewer", **FIRMWARE},
            headers=ops,
        )
    assert r.json()["subject"] == ALICE and r.json()["label"] == "github:alice"
    assert events[0]["details"]["replaces"] == "developer, maintainer"
    assert sorted(me(b).json()["roles"]) == ["maintainer:boot", "viewer:firmware"]
    left = [(g.subject, g.role) for g in file(home).read().grants if g.project == "firmware"]
    assert sorted(left) == [("*", "viewer"), (ALICE, "viewer"), ("github:zoe", "developer")]


def test_a_teams_higher_role_stays_and_the_preview_says_so(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    b = login(d, idp)
    save(home, given({"firmware": {"maintainer": ["github:@acme/fw", ALICE]}}))
    got = preview(d, ops, subject=ALICE, role="viewer", **FIRMWARE)
    assert got["loses"] == []
    assert got["still"] == ["Still maintainer of firmware, through github:@acme/fw"]
    body = {"subject": ALICE, "role": "viewer", **FIRMWARE}
    assert browser(d).post("/access/grants", json=body, headers=ops).status_code == 201
    assert me(b).json()["roles"] == ["maintainer:firmware"]
    d.config.auth.admins = ["github:alice"]
    got = preview(d, ops, subject=ALICE, role="viewer", **FIRMWARE)
    assert got["still"] == [
        "Still an admin, who may do everything, by auth.admins[0] in config.yaml"
    ]


def test_a_grant_to_a_name_pinned_to_someone_else_is_left_alone(started, idp, ops, home):  # noqa: F811
    """The login is alice's now, but the grant is for the account that had it before."""
    d = started(cfg(idp))
    login(d, idp)
    save(home, given({"firmware": {"maintainer": ["github:alice"]}}))
    (home.root / "auth" / "pins.json").write_text(json.dumps({"github:alice": "1"}))
    got = preview(d, ops, subject=ALICE, role="viewer", **FIRMWARE)
    assert got["replaces_all"] == [] and got["loses"] == []
    # and the name alone doesn't say which of the two is meant
    body = {"subject": "github:alice", "role": "viewer", **FIRMWARE}
    r = browser(d).post("/access/grants", json=body, headers=ops)
    assert r.status_code == 422 and r.json()["code"] == "ambiguous_person"
    assert "github:id/1" in r.json()["error"] and ALICE in r.json()["error"]
    assert [g.role for g in file(home).read().grants] == ["maintainer"]


# ------------------------------------------------------------------ suspending
def suspend(d, ops, person=IN_PATH, **body):
    return browser(d).post(f"/access/people/{person}/suspend", json=body or None, headers=ops)


def restore(d, ops, person=IN_PATH):
    return browser(d).post(f"/access/people/{person}/restore", headers=ops)


def listed(d, ops):
    return {p["id"]: p for p in browser(d).get("/auth/people", headers=ops).json()["people"]}


def test_suspending_ends_sessions_and_refuses_logins_until_restored(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    save(home, given({"firmware": {"maintainer": [ALICE]}}))
    b, other = login(d, idp), login(d, idp)
    with audit.capture() as events:
        r = suspend(d, ops, reason="left the team")
    assert r.status_code == 200 and r.json()["sessions_ended"] == 2 and r.json()["tokens"] == []
    assert [(e["kind"], e["details"]["reason"]) for e in events] == [
        ("access.suspended", "left the team")
    ]
    assert me(b).status_code == 401 and other.get("/runs").status_code == 401
    alice = listed(d, ops)[ALICE]
    assert alice["state"] == "suspended" and alice["sessions"] == 0
    assert alice["suspension"]["by"] == "ops" and alice["suspension"]["reason"] == "left the team"
    assert [r["role"] for r in alice["roles"]] == ["maintainer"]

    again = browser(d)
    with audit.capture() as events:
        r = web_login(again, idp, "github")
    assert r.status_code == 403 and "suspended" in r.text and "left the team" not in r.text
    assert COOKIE not in r.headers.get("set-cookie", "")
    assert [(e["kind"], e["details"]["reason"]) for e in events] == [
        ("auth.login_failed", "suspended")
    ]
    assert restore(d, ops).json() == {"ok": True}
    assert me(b).status_code == 401, "the sessions from before stay ended"
    assert me(login(d, idp)).json()["roles"] == ["maintainer:firmware"]
    r = restore(d, ops)
    assert r.status_code == 404 and r.json()["code"] == "not_suspended"


def test_a_login_that_passed_its_check_before_the_suspension_gets_no_session(
    started,  # noqa: F811
    idp,  # noqa: F811
    ops,
    monkeypatch,
):
    d = started(cfg(idp))
    login(d, idp)
    check = SessionTable.login_refusal

    def then_suspended(self, ident, provider):
        why = check(self, ident, provider)
        assert suspend(d, ops).status_code == 200
        return why

    monkeypatch.setattr(SessionTable, "login_refusal", then_suspended)
    b = browser(d)
    r = web_login(b, idp, "github")
    assert r.status_code == 403 and COOKIE not in r.headers.get("set-cookie", "")
    assert restore(d, ops).status_code == 200
    assert d.sessions.list() == []


def test_a_session_being_created_while_someone_is_suspended_is_ended(
    started,  # noqa: F811
    idp,  # noqa: F811
    ops,
    home,
    monkeypatch,
):
    """The other order: the session's own check has passed, and it isn't in the database yet."""
    d = started(cfg(idp))
    login(d, idp)
    remember, answers = people.remember, []
    t = threading.Thread(target=lambda: answers.append(suspend(d, ops)))

    def meanwhile(conn, row):
        t.start()
        while file(home).read().suspension(ALICE) is None:  # written: now it ends sessions
            pass
        t.join(0.3)
        remember(conn, row)

    monkeypatch.setattr(people, "remember", meanwhile)
    ident = oidc.Identity("github", "583231", "alice")
    secret, _ = d.sessions.create(ident, kind="cli", client_addr="", client_agent="")
    t.join(10)
    assert answers[0].json()["sessions_ended"] == 2
    assert restore(d, ops).status_code == 200
    r = browser(d).get("/auth/session", headers={"Authorization": f"Bearer {secret}"})
    assert r.status_code == 401


def test_an_approved_command_line_isnt_logged_in_once_its_person_is_suspended(
    started,  # noqa: F811
    idp,  # noqa: F811
    home,
):
    """Suspended by another process (`hil access`), which can't end the daemon's sessions."""
    d = started(cfg(idp))
    b, cli = login(d, idp), browser(d)
    start = start_device(cli)
    csrf = me(b).json()["csrf"]
    data = {"user_code": start["user_code"], "csrf": csrf, "decision": "approve"}
    assert b.post("/auth/device", data=data, headers=writes(b)).status_code == 200
    put_suspension(home)
    r = cli.post("/auth/device/token", json={"device_code": start["device_code"]})
    assert r.status_code == 400 and r.json()["error"] == "access_denied"
    assert me(b).status_code == 401
    save(home, given())  # lifted, by the same process: the session it met is ended
    assert me(b).status_code == 401


def put_suspension(home, person=ALICE, label="github:alice"):
    with file(home).change(config_admins=True) as data:
        data.suspended.append(Suspension(person_id=person, label=label, by="x", by_id="local:x"))


def test_an_admin_in_config_or_the_last_one_cant_be_suspended(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp, admins=["github:alice"]))
    b = login(d, idp)
    r = suspend(d, ops)
    assert r.status_code == 409 and r.json()["code"] == "config_admin"
    d.config.auth.admins = []
    last = save(home, given(admins=["github:alice"])).grants[0]
    r = suspend(d, ops)
    assert r.status_code == 409 and r.json()["code"] == "last_admin"
    r = browser(d).delete(f"/access/grants/{last.id}", headers=ops)
    assert r.status_code == 409 and r.json()["code"] == "last_admin"
    assert me(b).json()["roles"] == ["admin"], "and nothing was ended"
    r = suspend(d, ops, person="github:id~999")
    assert r.status_code == 404 and r.json()["code"] == "no_person"


def test_a_suspended_person_stays_listed_when_their_login_is_forgotten(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    put_suspension(home, "github:id/7", "github:mallory")
    gone = listed(d, ops)["github:id/7"]
    assert gone["person"] == "github:mallory" and gone["state"] == "suspended"
    assert gone["last_login_at"] is None
    assert restore(d, ops, "github:id~7").status_code == 200


def test_someone_without_a_role_is_waiting(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    login(d, idp)
    assert listed(d, ops)[ALICE]["state"] == "waiting"
    save(home, given({"boot": {"viewer": ["*"]}}))
    assert listed(d, ops)[ALICE]["state"] == "active"


def test_ids_in_a_path():
    ids = ["corp:id/a~b", "corp:id/x/y", "corp:id/x"]
    assert people.by_path(ids, "corp:id~a~b") == "corp:id/a~b"
    assert people.by_path(ids, "corp:id~x~y") == "corp:id/x/y"
    assert people.by_path(ids, "corp:id~z") is None
    with pytest.raises(ValueError):  # never the wrong person
        people.by_path([*ids, "corp:id/x~y"], "corp:id~x~y")


# ------------------------------------------------------------------ past the allow-list
def test_someone_an_invitation_admitted_passes_the_allow_list(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp, allow={"users": ["someone-else"]}))
    assert web_login(browser(d), idp, "github").status_code == 403
    access = given()
    access.admitted.append(Admission(person_id=ALICE, label="github:alice", invite="i"))
    save(home, access)
    b = login(d, idp)
    assert me(b).status_code == 200 and len(d.sessions.list()) == 1
    assert listed(d, ops)[ALICE]["may_log_in"] is True
    save(home, given())
    assert me(b).status_code == 401


# ------------------------------------------------------------------ a broken file, live streams
def test_an_access_file_that_cant_be_read_stops_people_but_not_tokens(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    b = login(d, idp)
    save(home, given({"firmware": {"viewer": ["*"]}}))
    assert b.get("/runs").status_code == 200
    file(home).path.write_text('{"grants": "github:secret-name"}')
    for r in (b.get("/runs"), me(b), web_login(browser(d), idp, "github")):
        assert r.status_code == 503 and "secret-name" not in r.text, r.text
    api = browser(d)
    assert api.get("/runs", headers=ops).status_code == 200
    assert TestClient(create_app(d, tcp=False)).get("/runs").status_code == 200
    [s] = api.get("/auth/sessions", headers=ops).json()
    for r in (
        api.get("/access", headers=ops),
        api.post("/access/grants", json={"subject": ALICE, "role": "admin"}, headers=ops),
        suspend(d, ops),
    ):
        assert r.status_code == 503 and r.json()["code"] == "access_unreadable", r.text
    assert "secret-name" in file(home).path.read_text(), "left for someone to repair"
    assert api.delete(f"/auth/sessions/{s['id']}", headers=ops).status_code == 200


def test_a_live_stream_ends_when_the_persons_access_changes(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    save(home, given({"firmware": {"viewer": [ALICE]}}))
    b = login(d, idp)
    [row] = d.sessions.list()
    p = d.sessions.principal(row)
    assert d.sessions.still(p)
    save(home, given({"firmware": {"developer": [ALICE]}}))
    assert not d.sessions.still(p)
    # the route itself: the stream would otherwise go on for ever
    ended = threading.Event()

    def follow():
        b.get("/events")
        ended.set()

    t = threading.Thread(target=follow, daemon=True)
    t.start()
    assert not ended.wait(1.5)
    suspend(d, ops)
    assert ended.wait(10)


# ------------------------------------------------------------------ roles left in config
def test_the_daemon_refuses_roles_left_in_config(home, idp):  # noqa: F811
    left = cfg(idp)
    left.repos[0].roles = RolesConfig(maintainer=["github:alice"])
    left.labs[0].admins = ["github:bob"]
    with pytest.raises(StartRefused, match="hil access import"):
        Daemon(home, left, None, poll=False)

    # by the command line: which entries, and no traceback; the config itself still loads
    from hillab.cli import app

    home.config_path.write_text(json.dumps(left.model_dump(mode="json", by_alias=True)))
    assert home.config().repos[0].roles is not None
    r = CliRunner().invoke(app, ["daemon", "--home", str(home.root)])
    assert r.exit_code == 2, r.output
    assert "repos[0].roles.maintainer[0]: github:alice" in r.output
    assert "labs[0].admins[0]: github:bob" in r.output
