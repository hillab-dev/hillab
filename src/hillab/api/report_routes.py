"""The static report over HTTP, on the TCP listener only: ``GET /report/...`` serves the folder
``report.auto`` builds, and ``GET /report.tar.gz`` sends a report as an archive (what
``hillab report --url`` unpacks), one project's with ``?project=``, built on demand.

The whole report shows every project and lab, so only a caller that may read all of them gets
it: the Unix socket's user, an admin, or a token with the read scope and no list of labs or
projects. One project's archive follows the ordinary read rule for that project.

``POST /report/session`` trades such a token, sent as a bearer, for a short-lived cookie that
opens ``/report/...`` in a browser (``api/report_cookie.py``): the dashboard's way to open the
report for someone who pasted a token.
"""

from __future__ import annotations

import re
import shutil
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from starlette.background import BackgroundTask

from hillab import policy
from hillab.api import report_cookie
from hillab.api.tokens import TokenRegistry
from hillab.principal import Principal

# The report's own pages: its stylesheet and logo from the same folder, fonts embedded, one
# inline script (the charts' hover). Nothing else, and never in a frame.
PAGE_CSP = (
    "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'unsafe-inline'; "
    "img-src 'self' data:; font-src data:; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'none'"
)
# A file a test wrote (under files/): never run on the coordinator's origin
FILE_CSP = "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"
PAGE_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}
IMAGES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
# shown in the browser as text: logs, traces, scripts, records
TEXT = {".log", ".txt", ".csv", ".sh", ".json", ".xml", ".yaml", ".yml", ".md", ".ini", ".cfg"}


def _out(daemon: Any) -> Path:
    from hillab.report.generate import default_out

    return default_out(daemon.home, daemon.config)


def _headers(rel: str, path: Path) -> tuple[str, dict[str, str], str | None]:
    """A served file's content type, headers and download name (None: shown inline)."""
    suffix = path.suffix.lower()
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"}
    if not rel.startswith("files/"):
        headers["Content-Security-Policy"] = PAGE_CSP
        headers["Referrer-Policy"] = "same-origin"
        return PAGE_TYPES.get(suffix, "application/octet-stream"), headers, None
    headers["Content-Security-Policy"] = FILE_CSP
    if suffix in IMAGES:
        return IMAGES[suffix], headers, None
    if suffix in TEXT:
        return "text/plain; charset=utf-8", headers, None
    return "application/octet-stream", headers, path.name


# Where a page's header has room for the way back to the dashboard (report/templates/base.html.j2).
# Filled in as the page is served, never in the file: the same folder is opened from disk,
# uploaded or hosted elsewhere, where there's no dashboard. Nothing a record holds can be the
# marker: the templates escape it.
DASHBOARD_MARK = b"<!--hillab:dashboard-->"
DASHBOARD_LINK = (
    b'<a class="to-dashboard" href="/ui"><svg viewBox="0 0 16 16" aria-hidden="true">'
    b'<path d="M14 8H3M8 3 3 8l5 5"/></svg>Dashboard</a>'
)


# Under a station's or a piece of equipment's name: its page on the dashboard, since the report
# has its state as it was when the report was built (report.generate.live_page wrote the path)
LIVE_MARK = re.compile(rb"<!--hillab:live (/ui/[A-Za-z0-9/~:%._-]+?)-->")
LIVE_LINK = rb'<p><a href="\1">Live state on the dashboard</a></p>'


def _has_dashboard(daemon: Any) -> bool:
    from hillab import plugins

    config = daemon.config
    return config.dashboard.enabled and any(p.name == "dashboard" for p in plugins.active(config))


def _html(daemon: Any, page: bytes) -> bytes:
    there = _has_dashboard(daemon)
    page = page.replace(DASHBOARD_MARK, DASHBOARD_LINK if there else b"", 1)
    return LIVE_MARK.sub(LIVE_LINK if there else b"", page, count=1)


RUN_PAGE = re.compile(r"runs/(r_[0-9A-Za-z]+)\.html")


def _no_run(daemon: Any, run_id: str) -> HTMLResponse:
    """A run's page that isn't in the report: a page that says why, still a 404. Links to a
    run's page go out before it finishes (a commit's pending status, say)."""
    from hillab.records.writer import ResultsTree
    from hillab.report.generate import no_run_page

    outcome: str | None = None
    try:
        outcome = ResultsTree(daemon.home.results).read_run(run_id).outcome
    except (OSError, ValueError):  # not started: it has no record yet
        if any(q["run_id"] == run_id for q in daemon.state.queue()):
            outcome = "queued"
    config = daemon.config
    html = no_run_page(
        run_id,
        outcome,
        auto=config.report.auto,
        dashboard=_has_dashboard(daemon),
    )
    _, headers, _ = _headers("runs/x.html", Path("x.html"))
    return HTMLResponse(
        _html(daemon, html.encode()),
        status_code=404,
        headers={**headers, "Cache-Control": "no-store"},
    )


def _archive(folder: Path, dest: Path) -> None:
    """``folder``'s files as a gzipped tar at ``dest``, paths relative to it. Regular files
    only; one removed while it's read (the report rebuilt meanwhile) is left out."""
    with tarfile.open(dest, "w:gz") as tar:
        for path in sorted(folder.rglob("*")):
            if path.is_symlink() or not path.is_file() or path.name.endswith(".tmp"):
                continue
            try:
                tar.add(path, arcname=path.relative_to(folder).as_posix(), recursive=False)
            except FileNotFoundError:
                continue


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with.
    On the Unix socket none: the report is a folder on this machine."""
    r = APIRouter()
    if not tcp:
        return r
    read = Depends(need("read"))
    bearer_read = need("read")
    cookies = report_cookie.ReportCookies(TokenRegistry(daemon.home.tokens))

    def page_reader(request: Request) -> Principal:
        """The caller of a report page: the report cookie, when the request sends no
        ``Authorization`` header and the cookie is live; else the ordinary credentials."""
        if "authorization" not in request.headers:
            p = cookies.resolve(request.cookies.get(report_cookie.COOKIE))
            if p is not None:
                return p
        return bearer_read(request)

    page_reader.scope = "read"  # type: ignore[attr-defined]
    page_reader.action = "read"  # type: ignore[attr-defined]
    page = Depends(page_reader)

    def whole(p: Principal) -> None:
        if not policy.reads_everything(p):
            raise HTTPException(
                403,
                f"the report shows every project and lab, and {p.kind} {p.name!r} may read "
                "only some of them: download one project's report instead "
                "(GET /report.tar.gz?project=NAME)",
            )

    @r.post("/report/session")
    def report_session(request: Request, response: Response, p: Principal = read) -> dict[str, str]:
        """A cookie that opens the whole report at ``/report/`` in a browser, for an API token
        sent as ``Authorization: Bearer``, never in the URL or a form. Only for a token that may
        read every project and lab (403 otherwise). The cookie is ``HttpOnly``,
        ``SameSite=Strict``, ``Path=/report``, ``Secure`` over https, and lasts 15 minutes
        (``expires_at``); it stops working as soon as the token is revoked. It opens the
        report's pages only, not ``/report.tar.gz`` or any other route. A login's session
        cookie opens the report already, so a session gets no report cookie."""
        if "authorization" not in request.headers:
            raise HTTPException(401, "send the token as Authorization: Bearer ...")
        if p.kind != "token":
            raise HTTPException(
                403, "only an API token gets a report cookie: a login opens the report already"
            )
        whole(p)
        from hillab import audit

        value, expires = cookies.issue(p)
        assert p.token is not None
        audit.emit(
            "report.cookie_issued",
            actor=p,
            subject=audit.Subject("token", p.token.id),
            client_addr=request.client.host if request.client else None,
            expires_in=report_cookie.TTL_S,
        )
        from datetime import UTC, datetime

        from hillab.util.timefmt import iso

        response.headers["Cache-Control"] = "no-store"
        response.set_cookie(
            report_cookie.COOKIE,
            value,
            max_age=report_cookie.TTL_S,
            path=report_cookie.path(request),
            secure=report_cookie.secure(request, getattr(daemon, "config", None)),
            httponly=True,
            samesite="strict",
        )
        return {"expires_at": iso(datetime.fromtimestamp(expires, UTC))}

    @r.get("/report", include_in_schema=False)
    def report_root(p: Principal = page) -> RedirectResponse:
        whole(p)
        # relative: right behind a proxy that serves the coordinator under a path too
        return RedirectResponse("report/", status_code=307)

    @r.get("/report/{path:path}", include_in_schema=False)
    def report_file(path: str, p: Principal = page) -> Response:
        whole(p)
        root = _out(daemon)
        if not (root / "index.html").is_file():
            raise HTTPException(404, "no report yet: run `hillab report` or set report.auto")
        root = root.resolve()
        target = (root / path).resolve()
        if not target.is_relative_to(root):
            raise HTTPException(404, "not found")
        if target.is_dir():
            target = target / "index.html"  # a folder's index page; never a listing
        if not target.is_file():
            if m := RUN_PAGE.fullmatch(path):
                return _no_run(daemon, m[1])
            raise HTTPException(404, "not found")
        rel = target.relative_to(root).as_posix()
        media, headers, download = _headers(rel, target)
        if media == PAGE_TYPES[".html"]:
            return Response(_html(daemon, target.read_bytes()), media_type=media, headers=headers)
        return FileResponse(target, media_type=media, headers=headers, filename=download)

    @r.get(
        "/report.tar.gz",
        response_class=FileResponse,
        responses={200: {"content": {"application/gzip": {}}}},
    )
    def report_archive(
        project: str | None = Query(None, description="That project's runs only"),
        p: Principal = read,
    ) -> FileResponse:
        """The static report as a gzipped tar of its folder, to publish elsewhere. Without
        ``project``: the whole report, for a caller that may read every project and lab. With
        it: that project's runs only (no stations or equipment pages), built on demand, for
        any caller that may read the project."""
        from hillab.report.generate import generate

        if project is None:
            whole(p)
        elif not policy.may(p, "read", project=project, config=daemon.config):
            raise HTTPException(403, f"{p.kind} {p.name!r} may not read project {project!r}")
        work = Path(tempfile.mkdtemp(prefix="hillab-report-"))
        try:
            folder = _out(daemon)
            if project is not None or not (folder / "index.html").is_file():
                if getattr(daemon, "index", None) is None:
                    raise HTTPException(503, "the daemon's index isn't open")
                folder = work / "report"
                generate(daemon.home, daemon.index, daemon.config, out=folder, project=project)
            _archive(folder, work / "report.tar.gz")
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        name = (
            f"hillab-report-{re.sub(r'[^A-Za-z0-9._-]+', '_', project)}.tar.gz"
            if project
            else "hillab-report.tar.gz"
        )
        return FileResponse(
            work / "report.tar.gz",
            media_type="application/gzip",
            filename=name,
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
            background=BackgroundTask(shutil.rmtree, work, ignore_errors=True),
        )

    return r
