"""The live dashboard plug-in (decision 0023): its pages, files and look."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hillab.api.app import create_app
from hillab.api.tokens import TokenRegistry
from hillab.home import Config, DashboardConfig, HealthConfig, ReportConfig
from hillab.sched.daemon import Daemon

pytestmark = pytest.mark.plugin("dashboard")

REPO = Path(__file__).resolve().parents[2]
STATIC = REPO / "src" / "hillab" / "integrations" / "dashboard" / "static"
PACKAGED = REPO / "src" / "hillab" / "design"


@pytest.fixture
def daemon(home, fake_lab):
    d = Daemon(home, Config(health=HealthConfig(canary_idle=None)), fake_lab, poll=False)
    d.start()
    yield d
    d.stop()


def bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def test_the_copies_of_the_design_are_the_design():
    """DESIGN.md's assets have one source, design/: the package's copies must match it."""
    pairs = {"tokens.css": "tokens.css", "icons/status.svg": "icons/status.svg"}
    pairs |= {f"fonts/{p.name}": f"fonts/{p.name}" for p in (REPO / "design" / "fonts").iterdir()}
    pairs |= {f"logo/{p.name}": f"logo/{p.name}" for p in (PACKAGED / "logo").iterdir()}
    for copy, original in pairs.items():
        a, b = PACKAGED / copy, REPO / "design" / original
        assert a.is_file(), f"{copy}: copy design/{original} into src/hillab/design/"
        digest = hashlib.sha256
        assert digest(a.read_bytes()).digest() == digest(b.read_bytes()).digest(), (
            f"src/hillab/design/{copy} differs from design/{original}: copy it again"
        )


def test_pages_are_frames_served_to_anyone(daemon):
    api = TestClient(create_app(daemon, tcp=True))
    piece = "/ui/equipment/bench-pi~hub-port:1-1.2%234"  # a piece's id has a "/" and may have "#"
    for path in ("/ui", "/ui/queue", "/ui/runs", "/ui/stations/fake-bench~nrf-a", piece):
        r = api.get(path)
        assert r.status_code == 200, path
        assert "default-src 'self'" in r.headers["content-security-policy"]
        assert 'id="g-passed"' in r.text  # the glyphs, inline
        assert "fake-bench/nrf-a" not in r.text or path.endswith("nrf-a")  # no data in a frame
    assert 'data-station="fake-bench/nrf-a"' in api.get("/ui/stations/fake-bench~nrf-a").text
    assert 'data-equipment="bench-pi/hub-port:1-1.2#4"' in api.get(piece).text
    js = api.get("/ui/static/app.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    font = api.get("/ui/static/fonts/archivo-latin.woff2")
    assert font.headers["content-type"] == "font/woff2"
    assert "max-age" in font.headers["cache-control"]  # no refetch, no flash, between pages
    assert js.headers["cache-control"] == "no-cache"  # the script is checked every time
    assert api.get("/ui/static/theme.js").status_code == 200
    for bad in ("/ui/static/../routes.py", "/ui/static/%2e%2e/routes.py", "/ui/static/nope.css"):
        assert api.get(bad).status_code == 404, bad
    assert ".innerHTML" not in js.text and "insertAdjacentHTML" not in js.text  # text only


def test_not_on_the_unix_socket_and_off_when_disabled(home, fake_lab):
    d = Daemon(home, Config(dashboard=DashboardConfig(enabled=False)), fake_lab, poll=False)
    assert TestClient(create_app(d, tcp=True)).get("/ui").status_code == 404
    d.config = Config()
    assert TestClient(create_app(d, tcp=False)).get("/ui").status_code == 404


def test_me_says_where_a_token_may_act(daemon, home):
    api = TestClient(create_app(daemon, tcp=True))
    tokens = TokenRegistry(home.tokens)
    _, reader = tokens.create("viewer", ["read"])
    _, operator = tokens.create("bench", ["read", "lab"], labs=["fake-bench"])
    me = api.get("/me", headers=bearer(reader)).json()
    assert me["name"] == "viewer"
    assert me["may"]["station.operate"]["any"] is False and me["may"]["submit"]["any"] is False
    me = api.get("/me", headers=bearer(operator)).json()
    assert me["may"]["station.operate"] == {"any": True, "projects": None, "labs": ["fake-bench"]}
    # the actions the dashboard adds (decision 0040): all three are the lab scope's
    for action in ("approve", "override", "rerun"):
        assert me["may"][action]["any"] is True, action
    me = api.get("/me", headers=bearer(reader)).json()
    assert not any(me["may"][a]["any"] for a in ("approve", "override", "rerun"))
    assert api.get("/me").status_code == 401


def test_the_build_is_told_only_to_a_caller_with_a_credential(daemon, home):
    """Bug reports need the coordinator's build: /me and /status say it, for the dashboard's
    footer and ``hil status``. Nothing public does (the API may face the internet)."""
    from hillab import __version__

    api = TestClient(create_app(daemon, tcp=True))
    _, reader = TokenRegistry(home.tokens).create("viewer", ["read"])
    assert api.get("/me", headers=bearer(reader)).json()["version"] == __version__
    assert api.get("/status", headers=bearer(reader)).json()["version"] == __version__
    for public in ("/ui", "/ui/runs", "/healthz", "/readyz", "/ui/static/app.js"):
        assert __version__ not in api.get(public).text, public
    page = api.get("/ui").text
    assert 'id="footer"' in page and 'id="build"' in page


def test_the_top_bar_links_the_report_when_there_is_one(daemon, home):
    """The Report link: to report.url, or to the coordinator's own /report once it has a
    report to serve; none before that. The page script shows it only to a caller /me says
    may open the whole report."""
    api = TestClient(create_app(daemon, tcp=True))
    daemon.config.report.out = str(home.root / "built")
    assert 'id="report-link"' not in api.get("/ui").text  # nothing built yet
    (home.root / "built").mkdir()
    (home.root / "built" / "index.html").write_text("<!doctype html>")
    page = api.get("/ui/runs").text
    assert '<a id="report-link" href="/report" hidden>Report</a>' in page
    daemon.config.report = ReportConfig(url="https://ci.example.com/hil-report")
    assert 'href="https://ci.example.com/hil-report" hidden>Report</a>' in api.get("/ui").text
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "report.hidden = !auth.me.report;" in script
    # a link carries the login's cookie, never a pasted token: with a token, a click on our own
    # /report first trades it for the report cookie (POST /report/session), then follows it
    assert 'api("POST", root[1] + "/session")' in script
    assert "location.assign(link.href)" in script


def test_me_says_whether_the_whole_report_is_the_callers_to_open(daemon, home):
    """/report shows every project and lab: a token limited to some of them can't open it, so
    the dashboard doesn't offer it."""
    api = TestClient(create_app(daemon, tcp=True))
    tokens = TokenRegistry(home.tokens)
    _, reader = tokens.create("viewer", ["read"])
    _, bench = tokens.create("bench", ["read", "lab"], labs=["fake-bench"])
    _, fw = tokens.create("fw", ["read"], projects=["fw"])
    assert api.get("/me", headers=bearer(reader)).json()["report"] is True
    for limited in (bench, fw):
        assert api.get("/me", headers=bearer(limited)).json()["report"] is False
        assert api.get("/report/", headers=bearer(limited)).status_code == 403


def test_views_are_filled_without_printing_null():
    """``replaceChildren(null)`` prints "null" (it showed on every station page): the pages
    fill their view through ``fill()``, which drops null, undefined and false as ``h()`` does."""
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "const fill = " in script
    assert "view().replaceChildren(" not in script, "fill(view(), ...) instead"


def test_evidence_is_shown_as_text_never_as_markup():
    """A job's files were written by its test (decision 0040, section 5): the page fetches them
    and shows them as text. Nothing it shows goes through innerHTML or into a frame."""
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "iframe", "document.write"):
        assert unsafe not in script.replace("never put in innerHTML", ""), unsafe
    assert "new TextDecoder().decode(" in script


def test_only_a_finished_run_links_to_its_report_page():
    """The report has no page for a run before it finishes. Every link to one is runHref's."""
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert script.count('REPORT + "/runs/"') == 1
    start = script.index("function runHref(id)")
    body = script[start : script.index("\n}", start)]
    assert "!LIVE_OUTCOMES.has(run.outcome)" in body and 'REPORT + "/runs/"' in body
    # and is opened as the Report link is: a pasted token is traded for the report cookie first
    assert script.count("runHref(") == 2 and script.count("openReport(e)") == 4


# ------------------------------------------------------------------ the Admin page (decision 0041)
def test_the_admin_page_is_a_frame_with_its_own_script(daemon, home):
    """The page has no data in it, so it's the same for everyone; its link stays hidden until
    /me says the caller may use it, and only this page loads the admin script."""
    api = TestClient(create_app(daemon, tcp=True))
    page = api.get("/ui/admin")
    assert page.status_code == 200 and "<title>Admin · HIL Lab</title>" in page.text
    assert '<a id="admin-link" href="/ui/admin" aria-current="page" hidden>Admin</a>' in page.text
    assert "/ui/static/admin.js" in page.text
    assert api.get("/ui/static/admin.js").status_code == 200
    lab = api.get("/ui").text
    assert '<a id="admin-link" href="/ui/admin" hidden>Admin</a>' in lab
    assert "/ui/static/admin.js" not in lab
    assert api.get("/ui/static/access.js").status_code == 200
    # its views are there when admin.js names them
    for name in ("access.js", "tokens.js", "invites.js"):
        assert api.get("/ui/static/" + name).status_code == 200
        assert page.text.index("/ui/static/" + name) < page.text.index("/ui/static/admin.js")
        assert "/ui/static/" + name not in lab


def test_every_audit_kind_has_words_on_the_admin_page():
    from hillab.audit.events import KINDS

    script = (STATIC / "admin.js").read_text(encoding="utf-8")
    table = script[script.index("const ACTIONS = {") : script.index("};")]
    assert set(re.findall(r'"([a-z_]+\.[a-z_]+)":', table)) == set(KINDS)
    # and each can be picked by what it's about
    about = script[script.index("const ABOUT = [") : script.index("];", script.index("ABOUT"))]
    assert set(re.findall(r'"([a-z]+)\.\*"', about)) == {k.split(".")[0] for k in KINDS}


@pytest.mark.parametrize("name", ["admin.js", "access.js", "tokens.js", "invites.js"])
def test_the_admin_scripts_show_text_only_and_keep_nothing(name):
    script = (STATIC / name).read_text(encoding="utf-8")
    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "iframe", "document.write"):
        assert unsafe not in script, unsafe
    assert "sessionStorage" not in script and "localStorage" not in script
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    saved = app[app.index("function saveView()") : app.index("function restoreView()")]
    assert "admin" not in saved


def test_a_login_too_old_for_an_action_isnt_a_logout():
    """The API answers 401 both to a caller it doesn't know and to a person whose login is older
    than auth.fresh. The page tells them apart by the message, and logs out only the first."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from fastapi import HTTPException

    from hillab.principal import Principal
    from hillab.service.auth.sessions import require_fresh

    who = Principal(
        kind="person", id="x:id/1", name="x:a", authenticated_at=datetime(2020, 1, 1, tzinfo=UTC)
    )
    config = SimpleNamespace(auth=SimpleNamespace(fresh="1h"))
    with pytest.raises(HTTPException) as e:
        require_fresh(who, "approve", config)  # type: ignore[arg-type]
    assert e.value.status_code == 401
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    prefix = script.split('why.startsWith("')[1].split('"')[0]
    assert e.value.detail.startswith(prefix)


def test_admin_theme_and_log_out_are_in_the_user_menu(daemon):
    """The header's tabs are the daily work. The menu is a button and a panel of ordinary
    controls, hidden until someone is logged in."""
    page = TestClient(create_app(daemon, tcp=True)).get("/ui").text
    nav = page[page.index("<nav") : page.index("</nav>")]
    assert "Admin" not in nav
    assert '<div id="account" class="account" hidden>' in page
    assert 'aria-expanded="false" aria-controls="account-panel"' in page
    panel = page[page.index('<div id="account-panel"') : page.index("</header>")]
    for part in ('id="admin-link"', 'data-choice="auto"', 'data-choice="dark"', 'id="signout"'):
        assert part in panel, part
    assert 'role="menu"' not in page


def test_log_out_ends_the_session_on_the_coordinator():
    """The session's cookie is HttpOnly: clearing the page alone left the person logged in."""
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'getElementById("signout").addEventListener("click", logOut)' in script
    body = script[script.index("async function logOut()") : script.index("function signOut(")]
    assert body.index('await api("POST", "/auth/logout")') < body.index("signOut(null)")


def test_a_login_comes_back_to_the_page_that_was_opened():
    """The button's address is this page's, with its query and hash, and the login accepts it."""
    from hillab.service.auth.routes import safe_next

    page = (STATIC.parent / "templates" / "page.html.j2").read_text(encoding="utf-8")
    assert '<a id="login" class="btn" href="/auth/login?next=/ui">' in page
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    aim = next(line for line in script.splitlines() if line.startswith("const loginAgain"))
    assert "location.pathname + location.search + location.hash" in aim
    shown = script[script.index("function showSignIn(") : script.index("async function logOut()")]
    assert "aimLogin()" in shown
    for back in ("/ui/admin#tab=audit&kind=auth", "/ui?equipment=hub%3A1-1", "/ui/stations/b/x"):
        assert safe_next(back) == back


def test_a_token_that_isnt_accepted_isnt_called_a_logout():
    """A mistyped token got "You're no longer logged in.", though nobody had been."""
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert script.count("no longer logged in") == 1
    # every way of finding out goes through the same words
    assert set(re.findall(r"signOut\((.*)\);", script)) == {"notLoggedIn()", "null"}
    assert "auth.token ? badToken()" in script


# ------------------------------------------------------------------ people's access (decision 0043)
def test_someone_logged_out_sees_no_tabs_and_can_skip_the_header(daemon):
    page = TestClient(create_app(daemon, tcp=True)).get("/ui").text
    body = page[page.index("<body") :]
    assert re.search(r"<(a|button|input)\b[^>]*>", body)[0].startswith('<a id="skip"')  # type: ignore[index]
    assert 'href="#main"' in body and '<main id="main" tabindex="-1">' in body
    css = (STATIC / "dashboard.css").read_text(encoding="utf-8")
    assert ":root[data-out] #tabs" in css
    theme = (STATIC / "theme.js").read_text(encoding="utf-8")
    assert '"data-out"' in theme  # before the first paint
    # the word Live is a button, so its explanation can be reached with the keyboard
    assert re.search(r'<button id="live"[^>]*type="button"', body)


def test_someone_with_no_role_is_told_so_and_sees_no_empty_lab(daemon):
    """A person's 403 on /me: not a lab with nothing in it."""
    page = TestClient(create_app(daemon, tcp=True)).get("/ui").text
    part = page[page.index('<section id="noaccess"') :]
    part = part[: part.index("</section>")]
    assert "You don't have access yet" in part and 'id="noaccess-login"' in part
    assert part.split(">")[0].endswith("hidden")


def test_a_persons_state_never_wears_a_runs_colours():
    """Red is failed, blue is broken: a suspended person is neither (DESIGN.md)."""
    script = (STATIC / "access.js").read_text(encoding="utf-8")
    assert not re.search(r"--tape-|st-(failed|broken|passed|suspect|quarantined|drained)", script)


def test_every_change_of_access_is_confirmed_first():
    """save() makes the change: it's called only from inside a confirmation."""
    script = (STATIC / "access.js").read_text(encoding="utf-8")
    calls = [m.start() for m in re.finditer(r"\bsave\(\{", script)]
    assert len(calls) == 5  # its definition, then: give, take, restore, suspend
    for at in calls[1:]:
        before = script[max(0, at - 700) : at]
        assert "confirmInline(" in before or "run: () =>" in before  # decide()'s panel
    # what's asked before the confirmation changes nothing
    asked = re.findall(r'api\("(?:POST|DELETE)", .*', script)
    assert len(asked) == 3
    for call in asked:
        assert "dry_run" in call or "/access/preview" in call, call
    # and a global admin takes a word typed
    assert 'word: all ? "admin" : null' in script


def test_a_link_in_a_confirmation_leads_somewhere():
    """render() leaves a confirmation alone, but the Admin page's address may have changed."""
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    [guard] = [x for x in app.splitlines() if 'active.closest(".confirming")' in x]
    assert '!changed.has("admin")' in guard
    admin = (STATIC / "admin.js").read_text(encoding="utf-8")
    assert "if (!rebuilt && document.querySelector" in admin  # and there it's left alone


def test_taking_a_persons_roles_away_is_one_request_judged_as_one():
    """Two grants of one person: a request each would answer for a state between the two."""
    script = (STATIC / "access.js").read_text(encoding="utf-8")
    take = script[script.index("async function takeRole(") :]
    take = take[: take.index("\n}")]
    assert '"also=" + id' in take and "for (" not in take
    assert 'if (place === "all" || team) {' in take  # however many grants there are


def test_a_token_shown_once_isnt_lost_and_isnt_kept():
    """It's drawn first, above an error too, and leaving the page asks. It's in no storage or
    address (the test above), and forgotten on logging out with everything else of the page."""
    admin = (STATIC / "admin.js").read_text(encoding="utf-8")
    assert "fill(out, madeView(at), error ?" in admin
    script = (STATIC / "tokens.js").read_text(encoding="utf-8")
    assert 'addEventListener("beforeunload"' in script
    kept = script[script.index("function keepMade(") :]
    assert "redrawAdmin()" in kept[: kept.index("\n}")]  # before the list is read again
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    drop = app[app.index("function dropView()") :]
    assert "state.admin = null" in drop[: drop.index("\n}")]


def test_the_token_form_knows_every_scope_and_the_limits_of_the_api():
    from hillab.api.tokens import EXPIRES_SOON, MAX_DAYS, SCOPES
    from hillab.home import Config, auth_days
    from hillab.policy import PERSONAL_SCOPES
    from hillab.service.auth.invites import NOTE_MAX

    script = (STATIC / "tokens.js").read_text(encoding="utf-8")
    table = script[script.index("const SCOPES = [") : script.index("];")]
    assert tuple(re.findall(r'^  \["([a-z]+)",', table, re.M)) == SCOPES
    assert f"const MAX_DAYS = {MAX_DAYS};" in script
    # the coordinator says how long personal ones and invitations last (/me); else the defaults
    fallback = re.search(r"const lastDays = .*?\|\| \{(.*?)\};", script)
    assert fallback is not None
    said = {k: int(v) for k, v in re.findall(r"(\w+): (\d+)", fallback.group(1))}
    assert said == auth_days(Config())
    personal = script[script.index("const PERSONAL_SCOPES = [") :]
    personal = personal[: personal.index("];")].replace("[SCOPES[0]", '["read", ')
    assert set(re.findall(r'\["([a-z]+)",', personal)) == PERSONAL_SCOPES
    # a personal one always expires: "never" isn't a number of days up to the most
    assert '!own || v === "other" || Number(v) <= most' in script
    assert f"SOON_MS = {EXPIRES_SOON.days} * 864e5" in script
    # an expiry unless they choose never: 90 days, or as long as the token it replaces
    assert "(old && lastedDays(old)) || (own ? lastDays().personal_token : 90), most)" in script
    invites = (STATIC / "invites.js").read_text(encoding="utf-8")
    assert f"const NOTE_MAX = {NOTE_MAX};" in invites


def test_revoking_and_cancelling_are_confirmed_first():
    for name in ("tokens.js", "invites.js"):
        script = (STATIC / name).read_text(encoding="utf-8")
        # only save() changes anything
        assert all("dry_run" in x for x in re.findall(r'api\("(?:POST|DELETE)".*', script))
        for m in re.finditer(r'calls: \[\["DELETE"', script):
            assert "confirmInline(" in script[max(0, m.start() - 1500) : m.start()]


def test_the_access_lab_answers_as_the_contract_says(tmp_path):
    """The stand-in coordinator the pages are looked at with (tests/helpers/access_lab.py)."""
    from tests.helpers.access_lab import app

    api = TestClient(app(tmp_path))
    people = api.get("/auth/people").json()
    states = {p["person"]: p["state"] for p in people["people"]}
    assert states["github:noname"] == "waiting" and states["github:gone"] == "suspended"
    forgotten = next(p for p in people["people"] if p["person"] == "github:long-gone")
    assert forgotten["last_login_at"] is None and forgotten["state"] == "suspended"
    assert {u["subject"] for u in people["unmatched"]} >= {"github:not-yet-here"}
    lower = {"subject": "github:id/6", "role": "viewer", "project": "firmware"}
    assert api.post("/access/preview", json=lower).json()["still"] == [
        "Still maintainer of firmware, through github:@acme/fw-leads"
    ]
    assert api.post("/access/people/github:id~1/suspend").json()["code"] == "config_admin"
    api.post("/_test/noaudit")
    given = api.post("/access/grants", json=lower)
    assert (given.status_code, given.json()["code"]) == (503, "audit_unavailable")
    assert "github:id/6" not in {
        g["subject"] for g in api.get("/access").json()["grants"] if g["project"] == "firmware"
    }
    cut = api.post("/access/people/github:id~2/suspend")
    assert (cut.status_code, cut.json()["code"]) == (503, "not_recorded")
    assert cut.json()["sessions_ended"] == 2


def test_the_access_lab_has_tokens_and_invitations(tmp_path):
    from tests.helpers.access_lab import app

    api = TestClient(app(tmp_path))
    made = api.post("/tokens", json={"name": "ci", "scopes": ["read"], "expires_in_days": 90})
    assert made.status_code == 201 and made.json()["secret"].startswith("EXAMPLE")
    would = api.delete("/tokens/tok_example_004?dry_run=true").json()
    assert would["dry_run"] and [t["id"] for t in would["also"]] == would["also_revoked"]
    also = api.delete("/tokens/tok_example_004").json()["also_revoked"]
    assert also == would["also_revoked"]
    assert set(also) == {"tok_example_005", "tok_example_006"}
    api.post("/_test/noaudit")
    refused = api.post("/tokens", json={"name": "ci-2", "scopes": ["read"]})
    assert (refused.status_code, refused.json()["code"]) == (503, "audit_unavailable")
    cut = api.delete("/access/invites/inv_0")
    assert (cut.status_code, cut.json()["code"]) == (503, "not_recorded")
    assert [i["id"] for i in api.get("/access/invites").json()] == ["inv_2", "inv_1"]


def test_your_tokens_is_a_page_of_its_own(daemon):
    api = TestClient(create_app(daemon, tcp=True))
    page = api.get("/ui/tokens")
    assert page.status_code == 200 and "Your tokens" in page.text
    assert "/ui/static/tokens.js" in page.text
    assert '<a id="tokens-link" href="/ui/tokens" aria-current="page" hidden>' in page.text
    assert '<a id="tokens-link" href="/ui/tokens" hidden>' in api.get("/ui").text


def test_the_access_lab_as_a_maintainer(tmp_path):
    """Only their projects, and only the roles they may give."""
    from tests.helpers.access_lab import app

    api = TestClient(app(tmp_path, scenario="maintainer"))
    may = api.get("/me").json()["may"]
    assert may["access.project"]["any"] and not may["access.manage"]["any"]
    seen = api.get("/access").json()
    assert (seen["all"], seen["roles"]) == (False, ["viewer", "developer"])
    assert {g["project"] for g in seen["grants"]} == {"firmware", "bootloader"}
    assert all(g["changeable"] == (g["role"] != "maintainer") for g in seen["grants"])
    assert api.get("/auth/people").status_code == 403
    assert api.get("/tokens").status_code == 403
    body = {"subject": "github:carol", "role": "maintainer", "project": "firmware"}
    assert api.post("/access/preview", json=body).status_code == 403
    body["role"] = "viewer"
    assert api.post("/access/preview", json=body).json()["suspended"] is None


# ------------------------------------------------------------------ the tour
def test_the_tour_is_on_every_page_and_in_the_user_menu(daemon):
    api = TestClient(create_app(daemon, tcp=True))
    for path in ("/ui", "/ui/queue", "/ui/runs", "/ui/admin", "/ui/stations/fake-bench~nrf-a"):
        page = api.get(path).text
        # after app.js, whose helpers it uses
        assert page.index("/ui/static/app.js") < page.index("/ui/static/tour.js"), path
        panel = page[page.index('<div id="account-panel"') : page.index("</header>")]
        assert '<button id="tour-start" type="button">Take the tour</button>' in panel, path
    script = api.get("/ui/static/tour.js").text
    assert ".innerHTML" not in script and "insertAdjacentHTML" not in script


def test_the_tour_goes_through_the_pages_in_the_tabs_order(daemon):
    """Each step is on a page the tour can open, and it never goes back to an earlier page."""
    from hillab.integrations.dashboard.routes import PAGES

    script = (STATIC / "tour.js").read_text(encoding="utf-8")
    pages = re.findall(r'\{ id: "\w+", page: "(\w+)"', script)
    assert list(dict.fromkeys(pages)) == list(PAGES)
    assert pages == sorted(pages, key=list(PAGES).index)
    paths = dict(re.findall(r'(\w+): "(/ui[/\w]*)"', script))
    assert set(paths) == set(PAGES)
    api = TestClient(create_app(daemon, tcp=True))
    for name, path in paths.items():
        assert f'data-page="{name}"' in api.get(path).text


def test_what_the_tour_lights_exists():
    """Renaming a class or id that a step points at would leave the step pointing at nothing."""
    script = (STATIC / "tour.js").read_text(encoding="utf-8")
    drawn = (STATIC / "app.js").read_text(encoding="utf-8")
    drawn += (STATIC.parent / "templates" / "page.html.j2").read_text(encoding="utf-8")
    words = set(re.findall(r"[\w-]+", drawn))
    targets = re.findall(r"\bat: \[(.*?)\], title", script)
    assert len(targets) == len(re.findall(r'\{ id: "\w+", page: "', script))
    targets += re.findall(r'(?:querySelector|getElementById)\("([^"]*)"\)', script)
    for name in re.findall(r"[.#]([a-z][\w-]*)", " ".join(targets)):
        assert name in words, name


def test_the_tour_is_short_and_says_whose_fault_early():
    script = (STATIC / "tour.js").read_text(encoding="utf-8")
    ids = re.findall(r'\{ id: "(\w+)", page: "', script)
    assert len(ids) <= 7
    assert ids[1] == "outcome"  # failed or broken: what most people come to find out


def test_the_tours_sheet_has_one_query_in_the_script_and_the_styles():
    script = (STATIC / "tour.js").read_text(encoding="utf-8")
    css = (STATIC / "dashboard.css").read_text(encoding="utf-8")
    query = script.split('window.matchMedia("')[1].split('"')[0]
    assert f"@media {query} {{" in css
