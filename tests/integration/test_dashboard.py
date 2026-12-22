"""The live dashboard plug-in (decision 0023): its pages, files and look."""

from __future__ import annotations

import hashlib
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
