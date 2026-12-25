"""Someone a maintainer's invitation let past the allow-list, and other findings of the review of
delegation and personal tokens (decision 0043, sections 9 to 11)."""

# ruff: noqa: F811
from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from hillab import audit
from hillab.cli import app
from hillab.home import Home
from hillab.service.auth.access import AccessFile, Grant, Invite
from tests.helpers.access import BY, given, save
from tests.helpers.fake_idp import FakeUser
from tests.unit.test_delegation import (  # noqa: F401  (fixtures)
    OUTSIDER,
    accept,
    bearer,
    browser,
    clock,
    idp,
    in_path,
    invite,
    login,
    me,
    mint,
    pid,
    started,
    w,
    web_login,
)
from tests.unit.test_ops_backup import (  # noqa: F401
    _restore_into_another_index,
    make_home,
    take,
)

pytestmark = [pytest.mark.posix_only, pytest.mark.plugin("auth")]

GONE = FakeUser(sub="4", login="zoe", orgs=[], teams=[])  # zoe, who left the org


def put(w, subject, role, project=None):
    with w.file.change(config_admins=True) as data:
        data.grants.append(Grant(subject=subject, role=role, project=project, **BY))


@pytest.mark.parametrize(
    ("subject", "role"),
    [
        ("github:id/4", "maintainer"),
        ("github:zoe", "maintainer"),
        ("github:id/4", "admin"),
        ("github:zoe", "admin"),
        ("config", "admin"),
    ],
)
def test_a_maintainers_invitation_wakes_no_old_role(w, subject, role):
    if subject == "config":
        w.d.config.auth.admins.append("github:id/4")
    else:
        put(w, subject, role, "boot" if role == "maintainer" else None)
    old = mint(login(w, "zoe"))["secret"]
    w.idp.user = GONE
    assert web_login(browser(w.d), w.idp).status_code == 403
    b, r = accept(w, invite(login(w, "max"), "viewer"), GONE)
    assert r.status_code == 302
    assert me(b).json()["roles"] == ["viewer:fw"]
    assert b.get("/auth/people").status_code == 403
    theirs = me(bearer(w, old))
    assert theirs.status_code == 401 or theirs.json()["roles"] == ["viewer:fw"]


def test_a_login_typed_elsewhere_before_stays_asleep(w):
    put(w, "github:bob", "maintainer", "boot")
    b, _ = accept(w, invite(login(w, "max")))
    assert me(b).json()["roles"] == ["viewer:fw"]


def test_what_an_admin_gives_a_guest_later_counts(w):
    b, _ = accept(w, invite(login(w, "max")))
    body = {"subject": "github:id/77", "role": "developer", "project": "boot"}
    assert login(w, "ada").post("/access/grants", json=body).status_code == 201
    assert sorted(me(b).json()["roles"]) == ["developer:boot", "viewer:fw"]


def test_a_guest_who_joins_the_org_is_a_guest_no_more(w):
    put(w, "*", "viewer", "boot")
    b, _ = accept(w, invite(login(w, "max")))
    assert me(b).json()["roles"] == ["viewer:fw"]
    w.idp.user = FakeUser(sub="77", login="bob", orgs=[("acme", 100)], teams=[])
    b = browser(w.d)
    assert web_login(b, w.idp).status_code == 302
    assert sorted(me(b).json()["roles"]) == ["viewer:boot", "viewer:fw"]
    w.idp.user = OUTSIDER  # and leaving it ends their access
    assert web_login(browser(w.d), w.idp).status_code == 403


def test_a_teams_dry_run_doesnt_name_a_guest_it_gives_nothing(w):
    team = [("acme", "fw", 200)]
    w.idp.user = FakeUser(sub="77", login="bob", orgs=[], teams=team)
    put(w, "github:@acme/fw", "viewer", "boot")
    accept(w, invite(login(w, "max")), w.idp.user)
    login(w, "zoe")  # in the team, and in the org
    g = next(g for g in w.file.read().grants if g.subject == "github:@acme/fw")
    r = login(w, "ada").delete(f"/access/grants/{g.id}", params={"dry_run": True}).json()
    assert [(p["person"], p["was"], p["now"]) for p in r["people"]] == [
        ("github:zoe", "viewer", None)
    ]


@pytest.mark.parametrize("first", ["github:id/77", "github:bob"])
def test_an_admission_goes_with_the_last_role_in_any_order(w, first):
    root = login(w, "ada")
    put(w, "github:bob", "viewer", "boot")
    put(w, "*", "viewer", "boot")
    b, r = accept(w, invite(root, "viewer"))
    assert r.status_code == 302
    ids = {g.subject: g.id for g in w.file.read().grants}
    second = ({"github:id/77", "github:bob"} - {first}).pop()
    for s in (first, second):
        assert root.delete(f"/access/grants/{ids[s]}").status_code == 200
    assert w.file.read().admitted == [] and me(b).status_code == 401


@pytest.mark.parametrize("how", ["machine", "personal"])
@pytest.mark.parametrize("body", [{"any_station": True}, {"station": "attic/s1"}, {}])
def test_a_token_reruns_only_in_its_labs(w, monkeypatch, how, body):
    save(w.home, given({"fw": {"developer": [pid("dev")]}}))
    w.d.config.labs[1].projects = ["fw", "boot"]
    if how == "personal":
        limits = {"scopes": ["lab"], "labs": ["bench"], "projects": ["fw"]}
        secret = mint(login(w, "dev"), **limits)["secret"]
    else:
        secret = w.store.create("m", ["lab"], labs=["bench"], projects=["fw"])[1]
    run = w.home.results / "runs" / "r1"
    run.mkdir(parents=True)
    rec = {"run_id": "r1", "repo": "https://example.com/acme/fw.git"}
    (run / "run.json").write_text(json.dumps(rec))
    job = {"run_id": "r1", "station_id": "attic/s1"}
    monkeypatch.setattr(w.d.index, "job", lambda j: {"id": j, **job})
    monkeypatch.setattr(w.d, "station_lab", lambda s: s.split("/")[0] if "/" in s else None)
    ran = []
    monkeypatch.setattr(w.d, "repro", lambda job, **kw: ran.append(kw) or {"run_id": "r2"})
    b = bearer(w, secret)
    assert b.post("/jobs/j1/repro", json=body).status_code == 403 and not ran
    if how == "personal":  # in its own lab it may
        assert b.post("/jobs/j1/repro", json={"station": "bench/s1"}).status_code < 300 and ran


def test_a_dry_run_counts_the_sessions_that_end(w, clock):
    login(w, "zoe")
    clock[0] += 3 * 3600  # idle now, and ended all the same
    login(w, "zoe")
    root, path = login(w, "ada"), f"/access/people/{in_path('zoe')}/suspend"
    assert root.post(path, json={"dry_run": True}).json()["sessions_ended"] == 2
    assert root.post(path).json()["sessions_ended"] == 2


@pytest.mark.parametrize("path", ["/access/grants", "/access/invites"])
def test_a_refusal_cant_fill_the_audit_log(w, path):
    body = {"role": "viewer", "project": "x" * 500_000}
    if "grants" in path:
        body["subject"] = "github:x"
    b = login(w, "max")
    with audit.capture() as events:
        assert b.post(path, json=body).status_code == 422
    assert all(len(json.dumps(e)) < 10_000 for e in events)


def test_a_restore_drops_invitations_even_if_the_config_wont_load(tmp_path, monkeypatch):
    home = make_home(tmp_path / "home")
    a = given({"fw": {"viewer": ["github:x"]}})
    end = "2099-01-01T00:00:00Z"
    i = Invite(sha256="0" * 64, role="viewer", project="fw", by="x", by_id="x", expires_at=end)
    a.invites.append(i)
    save(home, a)
    raw, _ = take(home)

    def broken(self):
        raise ValueError("config.yaml: a plugin it names isn't here")

    monkeypatch.setattr(Home, "config", broken)
    args = ["restore", "--home", str(tmp_path / "new"), "-"]
    r = CliRunner().invoke(app, args, input=raw)
    assert AccessFile.at(tmp_path / "new").read().invites == [] and "won't work" in r.output
