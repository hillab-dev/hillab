"""The daemon's HTTP API (decisions D4, D13, D14).

One FastAPI app per listener: on the Unix socket every request is the daemon's own user (no
token); on TCP each request needs a bearer token whose scopes allow it, and may only run repos
the daemon is configured for (a repo URL or local path is code to run).

The OpenAPI document (``/openapi.json``) is generated from these models and committed under
``schemas/`` like the other formats.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from hillab import __version__, plugins, policy
from hillab.api.access import make_access
from hillab.api.models import COMMIT as COMMIT
from hillab.api.models import REF as REF
from hillab.api.models import FiltersIn as FiltersIn
from hillab.audit import AuditUnavailable
from hillab.util.asgi import ReadBeforeAnswer

if TYPE_CHECKING:
    from hillab.sched.daemon import Daemon


API_VERSION = "1"


# ------------------------------------------------------------------ app
def openapi_document() -> str:
    """The OpenAPI document as committed in ``schemas/openapi.json`` (TCP listener's view)."""
    from types import SimpleNamespace

    stub: Any = SimpleNamespace(home=SimpleNamespace(tokens=Path("/nonexistent/tokens.json")))
    doc = create_app(stub, tcp=True).openapi()
    doc["info"]["description"] = doc["info"]["description"].split(" Served by")[0]
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def create_app(daemon: Daemon, *, tcp: bool) -> FastAPI:
    app = FastAPI(
        title="HIL Lab",
        version=API_VERSION,
        description=(
            "The HIL Lab daemon API. Over TCP, send `Authorization: Bearer <token>`. "
            f"Served by hillab {__version__}."
        ),
        # Over TCP the API may face the internet (decision 0027): no route map or version for
        # anyone who asks. The document is committed under schemas/ (openapi_document).
        docs_url=None if tcp else "/docs",
        redoc_url=None if tcp else "/redoc",
        openapi_url=None if tcp else "/openapi.json",
    )
    if tcp:
        from hillab.api.limits import BodyLimit

        app.add_middleware(BodyLimit)
    app.add_middleware(ReadBeforeAnswer)  # outermost: it sees every answer

    @app.exception_handler(HTTPException)
    async def _http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse({"error": str(exc.errors())}, status_code=422)

    @app.exception_handler(AuditUnavailable)
    async def _audit_down(_: Request, exc: AuditUnavailable) -> JSONResponse:
        return JSONResponse({"error": f"audit_unavailable: {exc}"}, status_code=503)

    @app.exception_handler(policy.Forbidden)
    async def _forbidden(_: Request, exc: policy.Forbidden) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=403)

    # every route is a router's: core's here (decision 0020, section 6), then the plug-ins'.
    # Attempts reach their stations through the workers plug-in's station proxy.
    from hillab.api import (
        agent_routes,
        history_routes,
        import_routes,
        ops_routes,
        report_routes,
        run_routes,
        station_routes,
        store_routes,
        submit_routes,
        token_routes,
    )

    acc = make_access(daemon, tcp=tcp)
    for core in (run_routes, station_routes, agent_routes):
        included = core.router(daemon, acc, tcp=tcp)
        _document_scopes(included.routes)
        app.include_router(included)
    for routes in (
        submit_routes,
        import_routes,
        history_routes,
        store_routes,
        ops_routes,
        report_routes,
        token_routes,
    ):
        included = routes.router(daemon, acc.need, tcp=tcp)
        _document_scopes(included.routes)  # before including: the app copies each route
        app.include_router(included)
    for included in plugins.routers(daemon, acc.need, tcp=tcp):  # the active plug-ins' own
        _document_scopes(included.routes)
        app.include_router(included)
    return app


def _document_scopes(routes: Any) -> None:
    """Name each route's token scope in the OpenAPI document (``x-hillab-scope``)."""
    from fastapi.routing import APIRoute

    for route in routes:
        if not isinstance(route, APIRoute):
            continue
        deps = [*route.dependant.dependencies]
        scopes = set()
        actions = set()
        while deps:
            d = deps.pop()
            if getattr(d.call, "scope", None):
                scopes.add(d.call.scope)  # type: ignore[union-attr]
            if getattr(d.call, "action", None):
                actions.add(d.call.action)  # type: ignore[union-attr]
            deps.extend(d.dependencies)
        if scopes:
            route.openapi_extra = {**(route.openapi_extra or {}), "x-hillab-scope": min(scopes)}
        if actions:
            route.openapi_extra = {**(route.openapi_extra or {}), "x-hillab-action": min(actions)}
