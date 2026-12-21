"""The static report is one folder that works anywhere: moved, served alone, uploaded as a CI
artifact. One project's report holds that project's runs only. The coordinator serves the
report at /report to callers that may read everything, and sends it as an archive that
``hillab report --url`` unpacks."""

from __future__ import annotations

import io
import shutil
import tarfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from fastapi.testclient import TestClient

from hillab.api.app import create_app
from hillab.api.tokens import TokenRegistry
from hillab.home import ApiConfig, AuthConfig, Config, HealthConfig, RepoConfig
from hillab.plan.compile import Filters
from hillab.records.index import Index
from hillab.report.generate import generate
from hillab.sched.daemon import Daemon
from hillab.sched.engine import Engine, RunRequest
from tests.integration.test_gates_report import git, setup

DEMO = "https://example.com/acme/demo.git"
OTHER = "https://example.com/acme/other.git"


class Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in ("href", "src") and value:
                self.found.append(value)


def local_links(page: Path) -> list[str]:
    """The page's links to other files (not to the web, not to a place on the same page)."""
    p = Links()
    p.feed(page.read_text(encoding="utf-8"))
    out = []
    for href in p.found:
        u = urlsplit(href)
        if u.scheme or u.netloc or not u.path:  # https://..., data:..., #anchor
            continue
        out.append(unquote(u.path))
    return out


def broken_links(site: Path) -> list[str]:
    root = site.resolve()
    bad = []
    for page in sorted(site.rglob("*.html")):
        for href in local_links(page):
            target = (page.parent / href).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                bad.append(f"{page.relative_to(site)} -> {href}")
    return bad


def cfg(**kw) -> Config:
    c = Config(
        health=HealthConfig(canary_idle=None),
        repos=[RepoConfig(url=DEMO), RepoConfig(url=OTHER)],
        **kw,
    )
    c.adapters.git_notes = True
    return c


def run(project, home, fake_lab, config: Config, repo: str | None = None, **kw):
    engine = Engine(home, config, inventory=fake_lab, index=Index(home.index_location))
    return engine.execute(
        engine.prepare(RunRequest(plan_root=project, repo=repo, event="push", **kw))
    )


@pytest.fixture
def retried(project):
    """A plan whose unit test is retried once: a failing run has an earlier attempt."""
    setup(project)
    plan = project / "hillab.yaml"
    plan.write_text(plan.read_text().replace('args: ["', 'retries: 1\n    args: ["', 1))
    git(project, "add", "-A")
    git(project, "commit", "-qm", "retries")
    return project


def test_a_moved_report_links_only_to_files_inside_it(
    retried, home, fake_lab, tmp_path, monkeypatch
):
    config = cfg()
    run(retried, home, fake_lab, config)
    monkeypatch.setenv("FAKE_UNIT_FAIL", "1")
    failed = run(retried, home, fake_lab, config, filters=Filters(tests=["unit"]))
    u = next(j for j in failed.jobs if j.key.startswith("test:unit"))
    assert u.attempts == 2

    site = tmp_path / "site"
    generate(home, Index(home.index_location), config, site)
    moved = tmp_path / "elsewhere" / "report"
    shutil.copytree(site, moved)
    shutil.rmtree(site)
    assert broken_links(moved) == []

    linked = {h for page in moved.rglob("*.html") for h in local_links(page)}
    files = [h for h in linked if "files/" in h]
    assert files, "the pages link the files they show"
    assert not [h for h in linked if "results/" in h]
    assert any(h.endswith(".log") for h in files), files
    assert any(h.endswith("/repro.sh") for h in files), files
    page = next((moved / "tests").glob("unit*.html")).read_text()
    assert "Earlier attempts" in page
    earlier = [h for h in local_links(next((moved / "tests").glob("unit*.html"))) if "/1/" in h]
    assert earlier, "the earlier attempt's files are copied too"


def test_the_copies_are_incremental_and_pruned(retried, home, fake_lab, tmp_path):
    config = cfg()
    run(retried, home, fake_lab, config)
    index = Index(home.index_location)
    site = tmp_path / "site"
    generate(home, index, config, site)
    copies = sorted(p for p in (site / "files").rglob("*") if p.is_file())
    assert copies
    before = {p: p.stat().st_ino for p in copies}
    stale = site / "files" / "01GONE" / "job" / "1" / "console.log"
    stale.parent.mkdir(parents=True)
    stale.write_text("from a run that's gone")
    (site / "runs" / "01GONE.html").write_text("gone")
    generate(home, index, config, site)
    assert {p: p.stat().st_ino for p in copies} == before  # not copied again
    assert not stale.exists() and not (site / "files" / "01GONE").exists()
    assert not (site / "runs" / "01GONE.html").exists()


def test_a_link_out_of_an_attempt_is_not_copied(retried, home, fake_lab, tmp_path):
    """Test code writes the attachments: one that's a link to a file elsewhere on the
    coordinator stays out of a report that may be published."""
    config = cfg()
    rec = run(retried, home, fake_lab, config)
    secret = tmp_path / "coordinator-only.txt"
    secret.write_text("not for the report")
    from hillab.records.writer import ResultsTree

    tree = ResultsTree(home.results)
    job = next(j for j in rec.jobs if j.kind == "test")
    path = tree.records(rec.run_id)[0]
    record = tree.read_record(path)
    (path.parent / "leak.txt").symlink_to(secret)
    record.attachments.append("leak.txt")
    record.attachments.append("../../../../../../coordinator-only.txt")
    tree.write_record(record)
    assert job
    site = tmp_path / "site"
    generate(home, Index(home.index_location), config, site)
    assert not any(p.name in ("leak.txt", "coordinator-only.txt") for p in site.rglob("*"))


def test_tokens_are_scrubbed_from_what_the_report_copies(retried, home, fake_lab, tmp_path):
    """An attempt that had no secrets, and repro.sh, get no redaction pass where they're
    written: the copies the report may publish still never carry a HIL Lab token."""
    from hillab.records.writer import ResultsTree

    config = cfg()
    rec = run(retried, home, fake_lab, config)
    tree = ResultsTree(home.results)
    token = "hlt_" + "A1b2C3d4" * 4
    for path in tree.records(rec.run_id):  # every attempt's files, whichever the pages show
        record = tree.read_record(path)
        for name in record.attachments:
            f = path.parent / name
            if f.is_file():
                f.write_text(f.read_text() + f"\nAuthorization: Bearer {token}\n")
        repro = tree.job_dir(rec.run_id, record.job_id) / "repro.sh"
        if repro.is_file():
            repro.write_text(repro.read_text() + f"# {token}\n")
    site = tmp_path / "site"
    generate(home, Index(home.index_location), config, site)
    copies = {p.name: p.read_text() for p in (site / "files").rglob("*") if p.is_file()}
    assert "repro.sh" in copies and len(copies) > 1
    assert not [n for n, text in copies.items() if token in text]
    assert all("***hlt_token***" in text for text in copies.values())
    generate(home, Index(home.index_location), config, site)  # a rebuild keeps the scrubbed copies
    assert not [p for p in (site / "files").rglob("*") if p.is_file() and token in p.read_text()]


def test_one_projects_report(project, home, fake_lab, tmp_path):
    setup(project)
    config = cfg()
    demo = run(project, home, fake_lab, config, repo=DEMO)
    other = run(project, home, fake_lab, config, repo=OTHER)
    index = Index(home.index_location)
    site = tmp_path / "site"
    # an earlier whole report in the same folder: its lab pages and other runs go
    generate(home, index, config, site)
    assert (site / "stations.html").exists() and (site / f"runs/{other.run_id}.html").exists()
    generate(home, index, config, site, project="demo")
    assert (site / f"runs/{demo.run_id}.html").exists()
    assert not (site / f"runs/{other.run_id}.html").exists()
    assert not (site / "stations.html").exists() and not (site / "stations").exists()
    assert not (site / "equipment.html").exists() and not (site / "equipment").exists()
    text = "\n".join(p.read_text() for p in site.rglob("*.html"))
    assert other.run_id not in text
    assert "stations/" not in text and "equipment.html" not in text
    assert "Project demo" in (site / "index.html").read_text()
    assert broken_links(site) == []
    tests = (site / "tests.html").read_text()
    assert "demo" in tests and ">other<" not in tests


# ------------------------------------------------------------------ the coordinator's /report
@pytest.fixture
def served(project, home, fake_lab):
    setup(project)
    config = cfg()
    demo = run(project, home, fake_lab, config, repo=DEMO)
    other = run(project, home, fake_lab, config, repo=OTHER)
    generate(home, Index(home.index_location), config)  # what report.auto builds
    d = Daemon(home, config, fake_lab, poll=False)
    d.start()
    reg = TokenRegistry(home.tokens)
    secrets = {
        "all": reg.create("all", ["read"])[1],
        "demo": reg.create("demo", ["read"], projects=["demo"])[1],
        "lab": reg.create("lab", ["read"], labs=["fake"])[1],
        "agent": reg.create("agent", ["agent"])[1],
    }
    try:
        yield d, TestClient(create_app(d, tcp=True)), secrets, demo, other
    finally:
        d.stop()


def h(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def test_the_coordinator_serves_the_report(served, home):
    _, client, tok, demo, _ = served
    assert client.get("/report/").status_code == 401
    r = client.get("/report", headers=h(tok["all"]), follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "report/"
    r = client.get("/report/", headers=h(tok["all"]))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert demo.run_id in r.text
    css = client.get("/report/assets/report.css", headers=h(tok["all"]))
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    page = home.report_dir / "runs" / f"{demo.run_id}.html"
    assert client.get(f"/report/runs/{demo.run_id}.html", headers=h(tok["all"])).text == (
        page.read_text()
    )
    log = next(p for p in (home.report_dir / "files").rglob("*.log"))
    rel = log.relative_to(home.report_dir).as_posix()
    r = client.get(f"/report/{rel}", headers=h(tok["all"]))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert r.headers["content-security-policy"].startswith("sandbox")
    assert r.headers["x-content-type-options"] == "nosniff"
    # no listings: a folder without an index page is not found
    assert client.get("/report/runs/", headers=h(tok["all"])).status_code == 404
    assert client.get("/report/files", headers=h(tok["all"])).status_code == 404


def test_the_whole_report_is_for_callers_who_may_read_everything(served):
    _, client, tok, _, _ = served
    for who in ("demo", "lab"):
        r = client.get("/report/", headers=h(tok[who]))
        assert r.status_code == 403, r.text
        assert "every project and lab" in r.json()["error"]
        assert client.get("/report.tar.gz", headers=h(tok[who])).status_code == 403
    assert client.get("/report/", headers=h(tok["agent"])).status_code == 403  # no read scope


def test_report_paths_stay_inside_the_folder(served, home):
    _, client, tok, _, _ = served
    (home.root / "outside.txt").write_text("not the report's")
    (home.report_dir / "files" / "link.txt").symlink_to(home.root / "outside.txt")
    for path in (
        "/report/%2e%2e/outside.txt",
        "/report/..%2Foutside.txt",
        "/report/files/%2e%2e/%2e%2e/outside.txt",
        "/report/files/link.txt",
        "/report/%2e%2e/tokens.json",
        "/report//etc/passwd",
    ):
        r = client.get(path, headers=h(tok["all"]))
        assert r.status_code == 404, (path, r.status_code, r.text[:200])
        assert "not the report's" not in r.text


def read_archive(data: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        return {
            m.name: tar.extractfile(m).read()  # type: ignore[union-attr]
            for m in tar.getmembers()
            if m.isfile()
        }


def test_the_report_as_an_archive(served):
    _, client, tok, demo, other = served
    r = client.get("/report.tar.gz", headers=h(tok["all"]))
    assert r.status_code == 200 and r.headers["content-type"] == "application/gzip"
    files = read_archive(r.content)
    assert "index.html" in files and f"runs/{other.run_id}.html" in files
    assert "stations.html" in files
    # one project's, for a token that may read it: built on demand
    r = client.get("/report.tar.gz", params={"project": "demo"}, headers=h(tok["demo"]))
    assert r.status_code == 200, r.text
    files = read_archive(r.content)
    assert f"runs/{demo.run_id}.html" in files and f"runs/{other.run_id}.html" not in files
    assert "stations.html" not in files
    assert other.run_id.encode() not in b"".join(files.values())
    r = client.get("/report.tar.gz", params={"project": "other"}, headers=h(tok["demo"]))
    assert r.status_code == 403


def test_hil_report_url_downloads_the_report(served, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from hillab.cli import app
    from hillab.cli.submit import Coordinator, Refused

    _, client, tok, demo, other = served

    def send(self, method, path, body, timeout):
        r = client.request(method, path, headers=h(self.credential))
        if r.status_code >= 400:
            raise Refused(r.status_code, r.json().get("error", ""))
        return r.content, r.headers

    monkeypatch.setattr(Coordinator, "_send", send)
    monkeypatch.setenv("HILLAB_TOKEN", tok["demo"])
    out = tmp_path / "public"
    url = "http://127.0.0.1:1"
    got = CliRunner().invoke(app, ["report", "--url", url, "--project", "demo", "--out", str(out)])
    assert got.exit_code == 0, got.output
    assert (out / f"runs/{demo.run_id}.html").is_file()
    assert not (out / f"runs/{other.run_id}.html").exists()
    assert broken_links(out) == []
    # again: the earlier download is replaced
    got = CliRunner().invoke(app, ["report", "--url", url, "--project", "demo", "--out", str(out)])
    assert got.exit_code == 0, got.output
    # the whole report: refused for a project's token
    got = CliRunner().invoke(app, ["report", "--url", url, "--out", str(tmp_path / "all")])
    assert got.exit_code == 1 and "every project and lab" in got.output
    # a folder with other things in it is left alone
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "notes.txt").write_text("mine")
    got = CliRunner().invoke(app, ["report", "--url", url, "--project", "demo", "--out", str(busy)])
    assert got.exit_code == 2 and (busy / "notes.txt").exists()


def test_an_archive_that_leaves_its_folder_is_refused(tmp_path):
    from hillab.cli.report import unpack

    for name in ("../evil.html", "/abs.html", "a/../../evil.html"):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo(name)
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
        dest = tmp_path / "dest"
        dest.mkdir(exist_ok=True)
        with pytest.raises(ValueError):
            unpack(buf.getvalue(), dest)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("index.html")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tar.addfile(info)
    with pytest.raises(ValueError):
        unpack(buf.getvalue(), tmp_path / "dest")
    assert not (tmp_path / "evil.html").exists()


def test_report_url_defaults_to_the_coordinators():
    base = {"repos": [RepoConfig(url=DEMO)]}
    assert Config(**base).report_url() is None
    auth = AuthConfig(public_url="https://hl.example/", admins=["github:root"])
    plain = Config(**base)  # login's own checks (a provider for each admin) aren't the point
    served = plain.model_copy(update={"api": ApiConfig(listen="127.0.0.1:0"), "auth": auth})
    assert served.report_url() == "https://hl.example/report"
    no_tcp = plain.model_copy(update={"auth": auth})
    assert no_tcp.report_url() is None  # no TCP listener: not served
    own = served.model_copy(update={"report": served.report.model_copy(update={"url": "x"})})
    assert own.report_url() == "x"
