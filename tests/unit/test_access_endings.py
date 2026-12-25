"""Access that must end when it's taken away, and what must not look like it did (decision 0043).
Each of these once left something working."""

from __future__ import annotations

import http.server
import json
import logging
import threading
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from hillab.api.tokens import TokenRegistry
from hillab.audit import AuditUnavailable
from hillab.cli import app
from hillab.service.auth import oidc
from hillab.service.auth.access import AccessFile, Admission, Invite
from hillab.util.fs import file_lock
from tests.helpers.access import given, save
from tests.helpers.fake_idp import TENANT, FakeUser
from tests.unit.test_access_cli import grants, h, hil, people  # noqa: F401
from tests.unit.test_access_routes import ALICE, cfg, login, ops, preview, suspend  # noqa: F401
from tests.unit.test_login import (  # noqa: F401
    PUBLIC,
    browser,
    clock,
    idp,
    me,
    started,
)
from tests.unit.test_ops_backup import (  # noqa: F401
    _restore_into_another_index,
    make_home,
    take,
)

pytestmark = [pytest.mark.posix_only, pytest.mark.plugin("auth")]


def cli(home, *args, code=0, **kw):
    r = CliRunner().invoke(app, [*args[:2], "--home", str(home.root), *args[2:]], **kw)
    assert r.exit_code == code, r.output
    return r.output


def save_config(d, home):
    home.config_path.write_text(json.dumps(d.config.model_dump(mode="json", by_alias=True)))


# ------------------------------------------------------------------ sessions and streams
def test_a_cli_restore_leaves_the_sessions_from_before_ended(started, idp, home):  # noqa: F811
    d = started(cfg(idp))
    save(home, given({"firmware": {"viewer": [ALICE]}}))
    save_config(d, home)
    b = login(d, idp)
    cli(home, "access", "suspend", ALICE)
    cli(home, "access", "restore", ALICE)  # the session wasn't used meanwhile
    assert me(b).status_code == 401
    assert me(login(d, idp)).status_code == 200


def test_an_idle_session_doesnt_hide_a_suspension(started, idp, home, clock):  # noqa: F811
    d = started(cfg(idp))
    save(home, given({"firmware": {"viewer": [ALICE]}}))
    save_config(d, home)
    login(d, idp)
    [row] = d.sessions.list()
    who = d.sessions.principal(row)
    clock[0] += 2 * 3600 + 60
    assert d.sessions.still(who)  # a stream goes on while its session is only idle
    cli(home, "access", "suspend", ALICE)
    assert not d.sessions.still(who)


@pytest.mark.parametrize("how", ["revoked", "expired"])
def test_a_tokens_stream_ends_with_it(started, idp, home, how):  # noqa: F811
    d = started(cfg(idp))
    reg = TokenRegistry(home.tokens)
    entry, secret = reg.create("watch", ["read"])
    ended = threading.Event()

    def follow():
        browser(d).get("/events", headers={"Authorization": f"Bearer {secret}"})
        ended.set()

    t = threading.Thread(target=follow, daemon=True)
    t.start()
    assert not ended.wait(1.5)
    if how == "revoked":
        reg.revoke(entry.id)
    else:
        raw = json.loads(home.tokens.read_text())
        raw["tokens"][0]["expires_at"] = "2020-01-01T00:00:00.000Z"
        home.tokens.write_text(json.dumps(raw))
    try:
        assert ended.wait(8)
    finally:
        d.stop_event.set()
        t.join(5)


def test_logging_out_everywhere_beats_a_device_login(started, idp, monkeypatch):  # noqa: F811
    d = started(cfg(idp))
    b = login(d, idp)
    dev = b.post("/auth/device", json={"client": "x"}).json()
    form = {"user_code": dev["user_code"], "csrf": me(b).json()["csrf"], "decision": "approve"}
    assert b.post("/auth/device", data=form, headers={"Origin": PUBLIC}).status_code == 200
    create = d.sessions.create

    def late(ident, **kw):
        d.sessions.revoke_person("github", "583231")  # it lands just before
        return create(ident, **kw)

    monkeypatch.setattr(d.sessions, "create", late)
    r = b.post("/auth/device/token", json={"device_code": dev["device_code"]})
    assert r.status_code == 400 and d.sessions.list() == []


def test_disowning_an_agent_closes_its_tunnel(home):
    from hillab.home import Config
    from hillab.remote.registry import owner_of_token, write_owner_record
    from hillab.sched.daemon import Daemon

    entry, _ = TokenRegistry(home.tokens).create("old", ["agent"])
    d = Daemon(home, Config(), None, poll=False)
    dropped = []
    d.tunnels = SimpleNamespace(url=lambda name: "http://127.0.0.1:1", drop=dropped.append)
    d._agent_owners["bench"] = owner_of_token(entry)
    write_owner_record(d.agents_dir, "bench", owner_of_token(entry))
    assert d.claim_tunnel("bench", f"token:{entry.id}") is None
    d.disown_agent("bench")
    assert dropped == ["bench"]


# ------------------------------------------------------------------ taking a role away
def test_losing_the_last_role_ends_an_invitations_way_in(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp, allow={"users": ["someone-else"]}))
    a = given({"firmware": {"developer": [ALICE]}, "boot": {"viewer": ["*"]}})
    a.admitted.append(Admission(person_id=ALICE, label="github:alice", invite="i"))
    save(home, a)
    b = login(d, idp)
    api = browser(d)
    # changing the role isn't losing it
    body = {"subject": ALICE, "role": "viewer", "project": "firmware"}
    new = api.post("/access/grants", json=body, headers=ops).json()
    assert me(b).status_code == 200
    assert api.delete(f"/access/grants/{new['id']}", headers=ops).status_code == 200
    assert me(b).status_code == 401 and AccessFile.at(home).read().admitted == []


def test_a_removal_says_which_role_stays(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    login(d, idp)
    a = save(home, given({"firmware": {"maintainer": [ALICE], "viewer": ["github:alice"]}}))
    first = next(g for g in a.grants if g.subject == ALICE)
    r = browser(d).delete(f"/access/grants/{first.id}", headers=ops)
    assert r.json()["still"] == ["Still viewer of firmware, through the grant to github:alice"]


def test_the_cli_says_which_role_stays(h):  # noqa: F811
    people(h, ("1", "alice"))
    a = save(h, given({"fw": {"maintainer": ["github:id/1", "github:alice"]}}))
    out = hil(h, "revoke", next(g.id for g in a.grants if ":id/" in g.subject))
    assert "They are still a maintainer of project fw" in out


@pytest.mark.parametrize("subject", ["github:id/583231\n", "github:alice\n"])
def test_a_newline_doesnt_make_a_second_person(started, idp, ops, home, subject):  # noqa: F811
    d = started(cfg(idp))
    login(d, idp)
    body = {"subject": subject, "role": "maintainer", "project": "firmware"}
    assert browser(d).post("/access/grants", json=body, headers=ops).status_code == 422
    save_config(d, home)
    cli(home, "access", "suspend", subject, code=2)


def test_an_entra_id_in_capitals_is_refused(started, idp, home):  # noqa: F811
    c = cfg(idp)
    p = c.auth.providers[0].model_copy(
        update={"name": "entra", "kind": "entra", "issuer": None, "tenant": TENANT}
    )
    p.allow = p.allow.model_copy(
        update={"users": [], "orgs": [], "teams": [], "groups": [TENANT.lower()]}
    )
    c.auth.providers, c.auth.admins = [p], []
    home.config_path.write_text(json.dumps(c.model_dump(mode="json", by_alias=True)))
    out = cli(home, "access", "suspend", "entra:id/ABCDEFAB-2222-3333-4444-555555555555", code=2)
    assert "lower case: entra:id/abcdefab-" in " ".join(out.split())


# ------------------------------------------------------------------ the last admin
@pytest.mark.parametrize("other", ["github:alcie", "gone:id/4"])
def test_an_admin_who_can_never_log_in_doesnt_count(started, idp, ops, home, other):  # noqa: F811
    d = started(cfg(idp))
    login(d, idp)
    a = save(home, given(admins=[ALICE, other]))
    mine = next(g for g in a.grants if g.subject == ALICE)
    r = browser(d).delete(f"/access/grants/{mine.id}", headers=ops)
    assert r.status_code == 409 and r.json()["code"] == "last_admin"
    theirs = next(g for g in a.grants if g.subject == other)
    assert browser(d).delete(f"/access/grants/{theirs.id}", headers=ops).status_code == 200


def test_a_login_that_looks_like_an_id_blocks_no_suspension():
    from hillab.service.auth.access import Suspension, has_admin

    a = given(admins=["corp:id/1"])
    a.suspended.append(Suspension(person_id="corp:id/66", label="corp:id/1", by="x", by_id="x"))
    assert has_admin(a)


# ------------------------------------------------------------------ what's recorded and shown
def test_an_apply_is_recorded_as_one_event(h, monkeypatch):  # noqa: F811
    from hillab import plugins

    seen = []

    class Sink:
        def write(self, e, required):
            seen.append(e)
            raise AuditUnavailable("disk full")

    monkeypatch.setattr(plugins, "offline_audit_sink", lambda home: Sink())
    f = h.root / "a.yml"
    f.write_text("admins: [github:x1, github:x2]\nprojects: {}\nlabs: {}\n")
    cli(h, "access", "apply", str(f), "--yes", code=1)
    assert len(seen) == 1 and grants(h) == set()


@pytest.mark.parametrize(
    "text",
    [
        "admins: []\nadmins: [github:x]\nprojects: {}\nlabs: {}\n",
        "admins: [\x01]\nprojects: {}\nlabs: {}\n",
        "admins: [!!python/object/apply:os.system [x]]\nprojects: {}\nlabs: {}\n",
        "admins: " + "[" * 3000 + "]" * 3000 + "\nprojects: {}\nlabs: {}\n",
    ],
)
def test_odd_yaml_gets_a_message(h, text):  # noqa: F811
    f = h.root / "a.yml"
    f.write_text(text)
    assert "nothing was changed" in cli(h, "access", "apply", str(f), "--yes", code=2).lower()


def test_a_preview_says_theyre_suspended(started, idp, ops, home):  # noqa: F811
    d = started(cfg(idp))
    login(d, idp)
    body = {"subject": ALICE, "role": "viewer", "project": "firmware"}
    assert preview(d, ops, **body)["suspended"] is False
    suspend(d, ops)
    assert preview(d, ops, **body)["suspended"] is True


def test_names_dont_forge_log_lines(started, idp, caplog):  # noqa: F811
    caplog.set_level(logging.INFO)
    d = started(cfg(idp))
    idp.user = FakeUser(sub="583231", login="alice\nFORGED line", orgs=[("acme", 1)])
    login(d, idp)
    assert "FORGED" in caplog.text
    assert not [r for r in caplog.records if "\n" in r.getMessage()]


def test_a_damaged_access_file_puts_no_hash_in_the_log(started, idp, home, caplog):  # noqa: F811
    d = started(cfg(idp))
    b = login(d, idp)
    path = AccessFile.at(home).path
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"invites": [{"id": "i", "sha256": ["feedbeef"], "role": None}]}))
    assert me(b).status_code == 503
    assert "invites.0.sha256" in caplog.text and "feedbeef" not in caplog.text


# ------------------------------------------------------------------ restoring a backup
def test_a_restore_drops_open_invitations_and_lists_the_rest(tmp_path):
    home = make_home(tmp_path / "home")
    TokenRegistry(home.tokens).create("ci-old", ["admin"])
    a = given({"fw": {"viewer": ["github:x"]}})
    a.invites.append(
        Invite(
            id="i_open",
            sha256="0" * 64,
            role="maintainer",
            project="fw",
            by="x",
            by_id="x",
            expires_at="2099-01-01T00:00:00Z",
        )
    )
    a.admitted.append(Admission(person_id="github:id/9", label="github:contractor", invite="i_0"))
    save(home, a)
    raw, _ = take(home)
    args = ["restore", "--home", str(tmp_path / "new"), "-"]
    r = CliRunner().invoke(app, args, input=raw)
    assert r.exit_code == 0, r.output
    assert "1 open invitation in the backup" in r.output
    assert "github:contractor" in r.output and "ci-old  admin" in r.output
    left = AccessFile.at(tmp_path / "new").read()
    assert left.invites == [] and len(left.admitted) == 1


# ------------------------------------------------------------------ tokens and providers
def test_a_held_token_lock_doesnt_hold_up_requests(tmp_path):
    reg = TokenRegistry(tmp_path / "tokens.json")
    _, secret = reg.create("ci", ["read"])
    with file_lock(tmp_path / "tokens.lock"):  # a stopped `hil token create`
        entry = reg.check(secret)
    assert entry is not None and entry.last_used_at is None
    assert reg.check(secret).last_used_at is not None


def test_an_access_token_isnt_sent_on_by_a_redirect():
    got = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            got.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(oidc.LoginError):
            oidc._http("GET", f"http://127.0.0.1:{srv.server_port}/userinfo", bearer="SECRET")
    finally:
        srv.shutdown()
        srv.server_close()
    assert got == ["/userinfo"]


def test_github_teams_past_the_first_hundred_count(monkeypatch):
    asked = []

    def http_(method, url, **kw):
        asked.append(url)
        return [{}] * (100 if url.endswith("&page=1") else 3)

    monkeypatch.setattr(oidc, "_http", http_)
    gh = SimpleNamespace(api="https://api")
    teams, more = oidc.GitHubProvider._pages(gh, "/user/teams", "t")
    assert len(teams) == 103 and not more and len(asked) == 2
    monkeypatch.setattr(oidc, "_http", lambda *a, **kw: [{}] * 100)
    assert oidc.GitHubProvider._pages(gh, "/user/teams", "t")[1] is True


def test_pins_that_arent_a_table_are_an_error(tmp_path):
    from hillab.service.auth.roles import Pins

    p = Pins(tmp_path / "pins.json")
    p.path.write_text("[]")
    with pytest.raises(ValueError, match="isn't a table"):
        p.check("github:alice", "1")
