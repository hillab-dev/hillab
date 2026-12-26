"""Invitations (decision 0043, section 5): the API, the invited person's pages, and what must
not work: a link used twice or by two at once, a guessed, cancelled or expired one, one
accepted for someone from another site, a suspended person's."""

from __future__ import annotations

import json
import logging
import re
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from hillab import audit
from hillab.audit import AuditUnavailable
from hillab.home import ApiConfig, AuthConfig, Config, LabConfig, RepoConfig
from hillab.principal import Principal
from hillab.service.auth import invites, sessions
from hillab.service.auth.access import (
    AccessError,
    AccessFile,
    Grant,
    Suspension,
    put_grant,
)
from hillab.service.auth.sessions import COOKIE, CSRF_HEADER, LOGIN_COOKIE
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

ADMIN = Principal(kind="local", id="local:root", name="root", scopes=frozenset({"admin"}))
ORIGIN = {"Origin": PUBLIC}
BOB = FakeUser(
    sub="77", login="bob", name="Bob", email="bob@else.example", email_verified=False, groups=[]
)


def config_for(idp, *kinds: str) -> Config:  # noqa: F811
    return Config(
        api=ApiConfig(listen=f"127.0.0.1:{free_port()}"),
        auth=AuthConfig(
            public_url=PUBLIC,
            admins=["corp:id/583231"],  # alice
            providers=[provider_cfg(idp, k) for k in kinds or ("oidc",)],
        ),
        repos=[RepoConfig(url="https://example.com/acme/fw.git")],
        labs=[LabConfig(id="bench", projects=["fw"])],
    )


@pytest.fixture
def world(started, idp, home):  # noqa: F811
    d = started(config_for(idp))
    return SimpleNamespace(d=d, idp=idp, file=AccessFile.at(home), cfg=d.config)


def invite(w, role="developer", **kw) -> str:
    """A new invitation's secret."""
    if role == "lab-admin":
        kw.setdefault("lab", "bench")
    else:
        kw.setdefault("project", "fw")
    return invites.create(w.file, w.d.config, ADMIN, role=role, **kw)[1]


def post(b, path, headers=ORIGIN, **form):
    return b.post(path, data=form, headers=headers)


def start(b, secret, provider="corp") -> str:
    """Choose a provider on the invitation's page: where the browser goes."""
    r = post(b, "/auth/invite/login", secret=secret, provider=provider)
    assert r.status_code == 200, r.text
    return r.json()["url"]


def finish(b, idp, url):  # noqa: F811
    back = urlsplit(idp.approve(url))
    return b.get(f"{back.path}?{back.query}")


def test_a_login_that_isnt_there_says_so(world):
    """Taken out of config.yaml since the page was opened. As a page, like every refusal here:
    JSON would be shown as a lost connection."""
    r = post(browser(world.d), "/auth/invite/login", secret=invite(world), provider="<old>")
    assert r.status_code == 404 and r.headers["content-type"].startswith("text/html")
    assert "no login called <b>&lt;old&gt;</b>" in r.text and "Reload this page" in r.text
    nothing_happened(world)


def nothing_happened(w, *, invites_left=1):
    data = w.file.read()
    assert data.grants == [] and data.admitted == [] and len(data.invites) == invites_left
    assert w.d.sessions.list() == []


# ------------------------------------------------------------------ accepting by logging in
pytestmark = [pytest.mark.posix_only, pytest.mark.plugin("auth")]


def test_an_invitation_lets_in_someone_the_allow_list_doesnt(world):
    world.idp.user = BOB
    assert web_login(browser(world.d), world.idp).status_code == 403  # not on the allow-list
    secret, b = invite(world), browser(world.d)
    page = post(b, "/auth/invite", secret=secret)
    assert page.status_code == 200
    for text in ("<b>root</b> invites you to the project <b>fw</b>", "developer", "value='corp'"):
        assert text in page.text
    url = start(b, secret)
    with audit.capture() as events:
        r = finish(b, world.idp, url)
    assert r.status_code == 302 and r.headers["location"] == "/"
    assert COOKIE in r.headers["set-cookie"]
    data = world.file.read()
    [g], [a] = data.grants, data.admitted
    # the account's immutable id: its email is unverified, and is nothing here
    assert (g.subject, g.label, g.role, g.project) == ("corp:id/77", "corp:bob", "developer", "fw")
    assert g.by_id == "local:root" and g.via == f"invite:{a.invite}"
    assert a.person_id == "corp:id/77" and data.invites == []
    assert [e["kind"] for e in events] == ["invite.accepted", "auth.login"]
    assert events[0]["actor"]["id"] == "corp:id/77" and events[0]["project"] == "fw"


def test_the_invited_person_has_the_role_on_their_next_request(world):
    world.idp.user = BOB
    b = browser(world.d)
    assert finish(b, world.idp, start(b, invite(world))).status_code == 302
    assert me(b).json()["roles"] == ["developer:fw"]
    again = browser(world.d)  # and without the invitation, next time
    assert web_login(again, world.idp).status_code == 302


def test_the_secret_and_its_hash_go_nowhere(world, caplog):
    """Not in a URL, a cookie, the log, the audit log or, but for the hash, the file."""
    caplog.set_level(logging.DEBUG)
    world.idp.user = BOB
    b = browser(world.d)
    with audit.capture() as events:
        secret = invite(world)
        page = post(b, "/auth/invite", secret=secret)
        r = post(b, "/auth/invite/login", secret=secret, provider="corp")
        done = finish(b, world.idp, r.json()["url"])
    said = "".join(x.getMessage() for x in caplog.records if x.name.startswith("hillab"))
    seen = [r.text, str(r.headers), str(done.headers), page.text, json.dumps(events), said]
    for text in seen:
        assert secret not in text and sessions.sha256(secret) not in text
    assert secret not in world.file.path.read_text()
    assert page.headers["cache-control"] == "no-store"


# ------------------------------------------------------------------ links that don't work
def test_someone_the_allow_list_lets_in_gets_only_the_role(world):
    b = browser(world.d)  # alice, who is on it
    assert finish(b, world.idp, start(b, invite(world))).status_code == 302
    data = world.file.read()
    assert [g.subject for g in data.grants] == ["corp:id/583231"] and data.admitted == []


def test_a_link_works_once(world):
    world.idp.user = BOB
    secret, b = invite(world), browser(world.d)
    assert finish(b, world.idp, start(b, secret)).status_code == 302
    for path in ("/auth/invite", "/auth/invite/login", "/auth/invite/accept"):
        r = post(browser(world.d), path, secret=secret, provider="corp")
        assert r.status_code == 404 and "was used, was cancelled or has expired" in r.text, path
        assert "set-cookie" not in r.headers


def test_two_people_with_one_link_at_the_provider_at_once(world):
    """Both began while it was good; the first back gets in, the other gets nothing."""
    secret = invite(world)
    one, two = browser(world.d), browser(world.d)
    url1, url2 = start(one, secret), start(two, secret)
    world.idp.user = BOB
    assert finish(one, world.idp, url1).status_code == 302
    world.idp.user = FakeUser(sub="88", login="eve", groups=[])
    with audit.capture() as events:
        r = finish(two, world.idp, url2)
    assert r.status_code == 404 and COOKIE not in r.headers["set-cookie"]
    assert events[0]["kind"] == "auth.login_failed"
    assert events[0]["details"]["reason"] == "invite:bad_invite"
    assert [a.person_id for a in world.file.read().admitted] == ["corp:id/77"]
    assert [g.subject for g in world.file.read().grants] == ["corp:id/77"]


def test_accepting_at_the_same_moment_gives_one_person_the_role(world):
    for round_ in range(5):
        sha = sessions.sha256(invite(world))
        gate, won, lost = threading.Barrier(8), [], []

        def go(n, sha=sha, gate=gate, won=won, lost=lost):
            who = Principal(kind="person", id=f"corp:id/{n}", name=f"corp:p{n}")
            gate.wait()
            try:
                # each its own AccessFile, as another process would have
                won.append(
                    invites.accept(
                        AccessFile(world.file.path), world.cfg, sha, who, world.d.sessions
                    )
                    and who.id
                )
            except AccessError as e:
                lost.append(e.code)

        threads = [
            threading.Thread(target=go, args=(n,)) for n in range(round_ * 8, round_ * 8 + 8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(won) == 1 and lost == ["bad_invite"] * 7
        data = world.file.read()
        assert data.invites == []
    assert len({g.via for g in data.grants}) == 5  # one each round


@pytest.mark.parametrize("how", ["cancelled", "expired", "inviter_suspended", "project_gone"])
def test_an_invitation_that_ends_during_the_login_lets_nobody_in(world, clock, how):  # noqa: F811
    world.idp.user = BOB
    secret, b = invite(world), browser(world.d)
    clock[0] += world.d.config.auth.invite_days * 86400 - 60  # a minute left
    url = start(b, secret)
    left = 1
    if how == "cancelled":
        [i] = world.file.read().invites
        invites.cancel(world.file, world.cfg, ADMIN, i.id)
        left = 0
    elif how == "expired":
        clock[0] += 61
    elif how == "inviter_suspended":
        with world.file.change(config_admins=True) as d:
            d.suspended.append(
                Suspension(person_id="local:root", label="root", by="x", by_id="local:x")
            )
    else:
        world.d.config = world.cfg.model_copy(update={"repos": []})
    r = finish(b, world.idp, url)
    assert r.status_code == 404 and COOKIE not in r.headers["set-cookie"]
    nothing_happened(world, invites_left=left)


def test_someone_on_the_allow_list_isnt_logged_in_by_a_dead_invitation(world):
    b = browser(world.d)
    url = start(b, invite(world))
    invites.cancel(world.file, world.cfg, ADMIN, world.file.read().invites[0].id)
    assert finish(b, world.idp, url).status_code == 404  # alice, who may log in without it
    assert me(b).status_code == 401
    assert web_login(b, world.idp).status_code == 302


@pytest.mark.parametrize("secret", ["", "hlinv_", "hlinv_" + "A" * 43, "é\x00"])
def test_a_guess_learns_nothing(world, secret):
    good = invite(world)
    bad = post(browser(world.d), "/auth/invite", secret=secret)
    assert bad.status_code == 404 and "fw" not in bad.text
    b = browser(world.d)
    world.idp.user = BOB
    finish(b, world.idp, start(b, good))
    # a used one says just what a guess does
    assert post(browser(world.d), "/auth/invite", secret=good).text == bad.text
    # the stored hash isn't a way in
    invite(world)
    stored = world.file.read().invites[0].sha256
    assert post(b, "/auth/invite", secret=stored).status_code == 404


@pytest.mark.parametrize("misbehave", ["access_denied", "wrong_nonce", "expired"])
def test_a_failed_login_leaves_the_invitation(world, misbehave):
    world.idp.user = BOB
    world.idp.misbehave.add(misbehave)
    secret, b = invite(world), browser(world.d)
    r = finish(b, world.idp, start(b, secret))
    assert r.status_code == 403 and "open its link again" in r.text
    nothing_happened(world)
    world.idp.misbehave.clear()
    assert finish(b, world.idp, start(b, secret)).status_code == 302


# ------------------------------------------------------------------ login CSRF
def test_an_invitations_login_only_ends_in_the_browser_that_began_it(world):
    """Someone who sends another person their own callback address gets them nowhere."""
    world.idp.user = BOB
    url = start(browser(world.d), invite(world))
    r = finish(browser(world.d), world.idp, url)
    assert r.status_code == 403 and COOKIE not in r.headers["set-cookie"]
    nothing_happened(world)


@pytest.mark.parametrize("path", ["/auth/invite", "/auth/invite/login", "/auth/invite/accept"])
@pytest.mark.parametrize("headers", [{}, {"Origin": "https://evil.example"}, {"Origin": "null"}])
def test_another_site_cant_post_an_invitation(world, path, headers):
    b = browser(world.d)
    web_login(b, world.idp)
    r = post(b, path, headers, secret=invite(world), provider="corp", csrf=me(b).json()["csrf"])
    assert r.status_code == 403 and "another site" in r.text
    assert LOGIN_COOKIE not in r.headers.get("set-cookie", "")
    assert world.file.read().grants == [] and len(world.file.read().invites) == 1


def test_an_invitation_in_a_query_is_ignored(world):
    secret, b = invite(world), browser(world.d)
    assert "fw" not in b.get("/auth/invite", params={"secret": secret}).text
    r = b.post("/auth/invite", params={"secret": secret}, headers=ORIGIN)
    assert r.status_code == 404
    r = b.get("/auth/login", params={"invite": secret, "secret": secret})
    world.idp.user = BOB
    assert finish(b, world.idp, r.headers["location"]).status_code == 403


# ------------------------------------------------------------------ accepting while logged in
def csrf_in(text: str) -> str:
    m = re.search(r"name='csrf' value='([^']+)'", text)
    assert m, text
    return m[1]


@pytest.fixture
def member(world):
    """Alice logged in, no longer an admin: on the allow-list, with no role."""
    world.d.config = world.cfg = world.cfg.model_copy(
        update={"auth": world.cfg.auth.model_copy(update={"admins": ["corp:id/1"]})}
    )
    b = browser(world.d)
    assert web_login(b, world.idp).status_code == 302
    return b


def test_someone_logged_in_accepts_with_the_account_the_page_shows(world, member):
    secret = invite(world, "viewer")
    page = post(member, "/auth/invite", secret=secret)
    assert "Accept as corp:alice" in page.text
    r = post(member, "/auth/invite/accept", secret=secret, csrf=csrf_in(page.text))
    assert r.status_code == 200 and "is now a viewer of <b>fw</b>" in r.text
    [g] = world.file.read().grants
    assert (g.subject, g.role) == ("corp:id/583231", "viewer")
    # the allow-list lets alice in: leaving it must still shut her out
    assert world.file.read().admitted == []


@pytest.mark.parametrize("csrf", ["", "wrong", "é"])
def test_accepting_needs_the_sessions_csrf_value(world, member, csrf):
    r = post(member, "/auth/invite/accept", secret=invite(world), csrf=csrf)
    assert r.status_code == 403 and "nothing was accepted" in r.text
    assert world.file.read().grants == [] and len(world.file.read().invites) == 1


def test_a_page_shown_for_one_account_doesnt_accept_for_another(world, member):
    """Another tab logged in as someone else since: the button said "Accept as alice"."""
    secret = invite(world)
    old = csrf_in(post(member, "/auth/invite", secret=secret).text)
    world.idp.user = FakeUser(sub="9", login="carol")
    assert web_login(member, world.idp).status_code == 302
    r = post(member, "/auth/invite/accept", secret=secret, csrf=old)
    assert r.status_code == 403 and world.file.read().grants == []


def test_accepting_needs_a_live_browser_session(world, member):
    secret = invite(world)
    csrf = csrf_in(post(member, "/auth/invite", secret=secret).text)
    member.post("/auth/logout", headers={**ORIGIN, CSRF_HEADER: csrf})
    r = post(member, "/auth/invite/accept", secret=secret, csrf=csrf)
    assert r.status_code == 401 and len(world.file.read().invites) == 1


def test_someone_who_can_already_do_it_is_told_to_leave_the_link(world):
    b = browser(world.d)
    web_login(b, world.idp)  # an admin
    r = post(b, "/auth/invite", secret=invite(world))
    assert "can already do this" in r.text and "Accept as" not in r.text


# ------------------------------------------------------------------ suspended, never lowered
def person(sub="77", login="bob") -> Principal:
    return Principal(kind="person", id=f"corp:id/{sub}", name=f"corp:{login}")


def test_a_suspended_person_cant_accept(world):
    with world.file.change(config_admins=True) as d:
        d.suspended.append(
            Suspension(person_id="corp:id/77", label="corp:bob", by="root", by_id="local:root")
        )
    world.idp.user = BOB
    b = browser(world.d)
    r = finish(b, world.idp, start(b, invite(world)))
    assert r.status_code == 403 and "suspended" in r.text
    assert COOKIE not in r.headers["set-cookie"]
    nothing_happened(world)


@pytest.mark.parametrize(
    ("have", "gives", "after", "kept"),
    [
        ("maintainer", "viewer", "maintainer", "maintainer"),
        ("developer", "developer", "developer", "developer"),
        ("viewer", "maintainer", "maintainer", None),
    ],
)
def test_accepting_never_lowers_a_role(world, have, gives, after, kept):
    with world.file.change(config_admins=True) as d:
        put_grant(
            d, Grant(subject="corp:id/77", role=have, project="fw", by="root", by_id="local:root")
        )
    secret = invite(world, gives)
    with audit.capture() as events:
        got = invites.accept(
            world.file, world.cfg, sessions.sha256(secret), person(), world.d.sessions
        )
    [g] = world.file.read().grants
    assert g.role == after and got.kept == kept
    assert (g.via == "manual") is (kept is not None)
    assert events[0]["details"].get("kept_role") == kept
    # used up, and they may log in: it's what the invitation was for
    assert world.file.read().invites == [] and world.file.read().is_admitted("corp:id/77")


def test_a_second_invitation_adds_a_place_and_admits_once(world):
    for role in ("viewer", "lab-admin"):
        invites.accept(
            world.file, world.cfg, sessions.sha256(invite(world, role)), person(), world.d.sessions
        )
    data = world.file.read()
    assert {(g.role, g.project, g.lab) for g in data.grants} == {
        ("viewer", "fw", None),
        ("lab-admin", None, "bench"),
    }
    assert len(data.admitted) == 1


def test_an_id_no_role_can_match_doesnt_use_up_the_invitation(world):
    with pytest.raises(AccessError) as e:
        invites.accept(
            world.file,
            world.cfg,
            sessions.sha256(invite(world)),
            person(sub="a at b", login="x"),
            world.d.sessions,
        )
    assert e.value.code == "bad_account"
    nothing_happened(world)


class Down:
    def write(self, event, required):
        if required:
            raise AuditUnavailable("disk full")


def test_nobody_gets_in_unrecorded(world):
    world.idp.user = BOB
    b = browser(world.d)
    url = start(b, invite(world))
    with audit.installed(Down()):
        r = finish(b, world.idp, url)
    assert r.status_code == 503 and COOKIE not in r.headers["set-cookie"]
    nothing_happened(world)


def test_suspended_between_accepting_and_the_session(world, monkeypatch):
    """The invitation was accepted, whole and on record; the suspension is what counts now."""
    world.idp.user = BOB
    b = browser(world.d)
    url = start(b, invite(world))
    create = world.d.sessions.create

    def late(ident, **kw):
        with world.file.change(config_admins=True) as d:
            d.suspended.append(
                Suspension(person_id="corp:id/77", label="corp:bob", by="root", by_id="local:root")
            )
        return create(ident, **kw)

    monkeypatch.setattr(world.d.sessions, "create", late)
    r = finish(b, world.idp, url)
    assert r.status_code == 403 and "<b>corp:bob</b> can't log in" in r.text
    assert COOKIE not in r.headers["set-cookie"] and world.d.sessions.list() == []
    data = world.file.read()
    assert data.invites == [] and len(data.grants) == len(data.admitted) == 1
    monkeypatch.undo()
    with world.file.change(config_admins=True) as d:
        d.suspended.clear()
    again = browser(world.d)  # restored: what they accepted is theirs
    assert web_login(again, world.idp).status_code == 302
    assert me(again).json()["roles"] == ["developer:fw"]


def test_an_access_file_that_cant_be_read_lets_nobody_in(world):
    world.idp.user = BOB
    b = browser(world.d)
    secret = invite(world)
    url = start(b, secret)
    world.file.path.write_text('{"schema_version": "9"}')
    assert finish(b, world.idp, url).status_code == 503
    r = post(b, "/auth/invite", secret=secret)
    assert r.status_code == 503 and "schema_version" not in r.text
    # nor does a browser get JSON for it, on the other login pages
    r = b.get("/auth/login", params={"provider": "corp"})
    r = finish(b, world.idp, r.headers["location"])
    assert r.status_code == 503 and "nobody can log in" in r.text


# ------------------------------------------------------------------ the pages
def test_the_links_page_needs_a_script_of_ours_and_says_so(world):
    r = browser(world.d).get("/auth/invite")
    assert r.status_code == 200
    assert "<noscript>" in r.text and "needs JavaScript" in r.text
    assert "'unsafe" not in r.headers["content-security-policy"]
    assert re.findall(r"<script[^>]*>([^<]*)</script>", r.text) == ["", ""]  # none inline
    js = browser(world.d).get("/auth/static/invite.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]


def test_what_people_typed_is_escaped(world):
    evil = Principal(kind="local", id="local:x", name="<img src=x>")
    _, secret = invites.create(world.file, world.cfg, evil, role="viewer", project="fw")
    text = post(browser(world.d), "/auth/invite", secret=secret).text
    assert "<img src=x>" not in text and "&lt;img src=x&gt;" in text


def test_the_note_is_for_admins(world):
    secret = invite(world, note="on probation")
    assert "probation" not in post(browser(world.d), "/auth/invite", secret=secret).text


def test_every_provider_is_offered(started, idp, home):  # noqa: F811
    d = started(config_for(idp, "oidc", "github"))
    w = SimpleNamespace(d=d, file=AccessFile.at(home))
    secret, b = invite(w), browser(d)
    text = post(b, "/auth/invite", secret=secret).text
    assert "value='corp'" in text and "value='github'>GitHub</button>" in text
    idp.user = FakeUser(sub="5", login="dora", orgs=[], teams=[])
    assert finish(b, idp, start(b, secret, "github")).status_code == 302
    assert AccessFile.at(home).read().grants[0].subject == "github:id/5"


# ------------------------------------------------------------------ the API
@pytest.fixture
def admin(world):
    b = browser(world.d)
    web_login(b, world.idp)
    b.headers.update({CSRF_HEADER: me(b).json()["csrf"], **ORIGIN})
    return b


def test_an_admin_makes_lists_and_cancels(world, admin):
    with audit.capture() as events:
        r = admin.post("/access/invites", json={"role": "viewer", "project": "fw", "note": "Bo"})
        assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
        made = r.json()
        link = urlsplit(made.pop("url"))
        assert f"{link.scheme}://{link.netloc}{link.path}" == f"{PUBLIC}/auth/invite"
        assert link.query == "" and len(link.fragment) > 40
        assert set(made) == {
            *("id", "role", "project", "lab", "note", "by", "created_at", "expires_at"),
            *("works", "problem"),
        }
        assert made["by"] == "corp:alice" and made["note"] == "Bo"
        assert admin.get("/access/invites").json() == [made]
        assert admin.delete(f"/access/invites/{made['id']}").json() == {"ok": True}
        gone = admin.delete(f"/access/invites/{made['id']}")
    assert gone.status_code == 404 and gone.json()["code"] == "no_invite"
    assert admin.get("/access/invites").json() == []
    assert [e["kind"] for e in events] == ["invite.created", "invite.cancelled"]
    assert link.fragment not in json.dumps(events)
    assert post(browser(world.d), "/auth/invite", secret=link.fragment).status_code == 404


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"role": "admin"}, "admin_invite"),
        ({"role": "admin", "project": "fw"}, "admin_invite"),
        ({"role": "viewer"}, "bad_place"),
        ({"role": "viewer", "lab": "bench"}, "bad_place"),
        ({"role": "lab-admin", "project": "fw"}, "bad_place"),
        ({"role": "lab-admin", "lab": "bench", "project": "fw"}, "bad_place"),
        ({"role": "viewer", "project": "nope"}, "unknown_project"),
        ({"role": "lab-admin", "lab": "nope"}, "unknown_lab"),
    ],
)
def test_invitations_that_cant_be_made(world, admin, body, code):
    r = admin.post("/access/invites", json=body)
    assert r.status_code == 422 and r.json()["code"] == code and r.json()["error"]
    assert world.file.read().invites == []


def test_only_an_admin_with_a_fresh_login_makes_them(world, admin, member, clock):  # noqa: F811
    body = {"role": "viewer", "project": "fw"}
    assert browser(world.d).post("/access/invites", json=body).status_code == 401
    # `member` is alice without her admin role: her other session has lost it too
    with audit.capture() as events:
        assert admin.post("/access/invites", json=body).status_code == 403
    assert [(e["kind"], e["outcome"]) for e in events] == [("invite.created", "refused")]
    world.d.config = config_for(world.idp)
    assert admin.post("/access/invites", json=body).status_code == 201
    clock[0] += 3700
    r = admin.post("/access/invites", json=body)
    assert r.status_code == 401 and "log in again" in r.json()["error"]


def test_without_the_audit_log_none_is_made_but_one_can_be_cancelled(world, admin):
    invite(world)
    [i] = world.file.read().invites
    with audit.installed(Down()):
        r = admin.post("/access/invites", json={"role": "viewer", "project": "fw"})
        assert r.status_code == 503 and world.file.read().invites == [i]
        r = admin.delete(f"/access/invites/{i.id}")
    assert r.status_code == 503 and "isn't in the audit log" in r.json()["error"]
    assert world.file.read().invites == []


def test_expired_ones_are_swept(world, admin, clock):  # noqa: F811
    invite(world)
    clock[0] += 3 * 86400
    second = invite(world, "viewer")
    clock[0] += 4 * 86400 + 1
    assert invites.sweep(world.file, world.cfg) == 1
    [left] = world.file.read().invites
    assert left.sha256 == sessions.sha256(second)
    before = world.file.path.stat().st_mtime_ns
    assert invites.sweep(world.file, world.cfg) == 0
    assert world.file.path.stat().st_mtime_ns == before  # nothing to do, nothing written


def test_an_admin_invitation_put_in_the_file_by_hand_gives_nothing(world):
    secret, b = invite(world), browser(world.d)
    with world.file.change(config_admins=True) as d:
        d.invites[0].role, d.invites[0].project = "admin", None
    assert post(b, "/auth/invite", secret=secret).status_code == 404
    with pytest.raises(AccessError):
        invites.accept(world.file, world.cfg, sessions.sha256(secret), person(), world.d.sessions)
    nothing_happened(world)


def test_an_expiry_that_cant_be_read_is_past(world):
    secret = invite(world)
    with world.file.change(config_admins=True) as d:
        d.invites[0].expires_at = "soon"
    assert post(browser(world.d), "/auth/invite", secret=secret).status_code == 404


def test_a_login_error_says_what_to_do_next(world):
    world.idp.misbehave.add("wrong_aud")
    r = web_login(browser(world.d), world.idp)
    assert "to the person who runs the coordinator" in r.text
    assert "<code>wrong_audience</code>" in r.text and "Try again" in r.text


def test_try_again_keeps_the_page_that_was_wanted(world):
    world.idp.misbehave.add("access_denied")
    r = web_login(browser(world.d), world.idp, nxt="/ui/runs?x=1&y=2")
    m = re.search(r"href='([^']*)'>Try again", r.text)
    assert m and parse_qs(urlsplit(m[1]).query)["next"] == ["/ui/runs?x=1&y=2"]


def test_an_unknown_provider_is_a_page(world):
    r = browser(world.d).get("/auth/login", params={"provider": "<b>x"})
    assert r.status_code == 404 and "&lt;b&gt;x" in r.text and "<b>x" not in r.text
