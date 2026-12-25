"""The dashboard's pages and files (decision 0023). Public: a page is a frame with no data in
it; its script fetches everything from the API with the caller's own credential."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

HERE = Path(__file__).parent
STATIC = HERE / "static"
# DESIGN.md's assets (tokens, fonts, glyphs, logo), shared with the login pages and the report
DESIGN = HERE.parents[1] / "design"

PAGES = {"lab": "Lab", "queue": "Queue", "runs": "Runs"}

# Everything from this origin; nothing inline but the glyph sprite (markup, not script)
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'"
)
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-cache",
}
TYPES = {
    ".css": "text/css",
    ".js": "text/javascript",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".txt": "text/plain",
}


@cache
def _env() -> Any:
    from jinja2 import Environment, FileSystemLoader, select_autoescape

    return Environment(
        loader=FileSystemLoader(HERE / "templates"),
        autoescape=select_autoescape(["html", "j2"]),
    )


@cache
def _sprite() -> str:
    text = (DESIGN / "icons" / "status.svg").read_text(encoding="utf-8")
    return text[text.index("<svg") :]  # without the file's comment


def router(daemon: Any) -> APIRouter:
    r = APIRouter(include_in_schema=False)

    def page(name: str, station: str | None = None, equipment: str | None = None) -> HTMLResponse:
        config = getattr(daemon, "config", None)
        link = getattr(config, "report_url", None)  # report.url, or the coordinator's /report
        report = link() if callable(link) else None
        report = report if isinstance(report, str) else None
        from hillab import plugins

        login = any(p.name == "auth" for p in plugins.active(config)) if config else False
        whole = report_link(daemon, report)
        html = (
            _env()
            .get_template("page.html.j2")
            .render(
                page=name,
                pages=PAGES,
                station=station,
                equipment=equipment,
                report=(report or "").rstrip("/"),
                report_link=whole,
                login=login,
                sprite=_sprite(),
            )
        )
        return HTMLResponse(html, headers=HEADERS)

    @r.get("/ui", response_class=HTMLResponse)
    def lab() -> HTMLResponse:
        return page("lab")

    @r.get("/ui/queue", response_class=HTMLResponse)
    def queue() -> HTMLResponse:
        return page("queue")

    @r.get("/ui/runs", response_class=HTMLResponse)
    def runs() -> HTMLResponse:
        return page("runs")

    @r.get("/ui/admin", response_class=HTMLResponse)
    def admin() -> HTMLResponse:
        # the same frame for everyone: the script asks /me what the caller may see
        return page("admin")

    @r.get("/ui/tokens", response_class=HTMLResponse)
    def tokens() -> HTMLResponse:
        return page("tokens")

    @r.get("/ui/stations/{station_id}", response_class=HTMLResponse)
    def station(station_id: str) -> HTMLResponse:
        return page("station", station=station_id.replace("~", "/"))

    @r.get("/ui/equipment/{piece_id}", response_class=HTMLResponse)
    def equipment(piece_id: str) -> HTMLResponse:
        # a piece's id is "<agent>/<kind>:<address>"; the page's path has "~" for its "/"
        return page("equipment", equipment=piece_id.replace("~", "/", 1))

    @r.get("/ui/static/{path:path}")
    def static(path: str) -> FileResponse:
        return static_file(path, STATIC, DESIGN)

    return r


def report_link(daemon: Any, url: str | None) -> str | None:
    """Where the top bar's Report link goes: ``report.url``, else the coordinator's own
    ``/report`` once it has a report to serve. None: no link. Whether the caller may open it
    is the page script's to decide, from ``GET /me``."""
    config = getattr(daemon, "config", None)
    if config is None:
        return None
    if config.report.url:
        return config.report.url
    from hillab.report.generate import default_out

    try:
        built = (default_out(daemon.home, config) / "index.html").is_file()
    except (AttributeError, OSError):
        return None
    return (url or "/report") if built else None


def static_file(path: str, *roots: Path) -> FileResponse:
    """``path`` under the first of ``roots`` that has it (the dashboard's or the login pages'
    own files, then the design's), or 404 for anything else, ``..`` included."""
    for root in roots:
        target = (root / path).resolve()
        if target.is_relative_to(root.resolve()) and target.is_file():
            break
    else:
        raise HTTPException(404, "no such file")
    # fonts and the logo change only with a release; script and styles are checked each time
    cache = "public, max-age=86400" if target.suffix in (".woff2", ".svg") else "no-cache"
    return FileResponse(
        target,
        media_type=TYPES.get(target.suffix, "application/octet-stream"),
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": cache},
    )
