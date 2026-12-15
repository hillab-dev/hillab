"""Health over HTTP: GET /healthz and GET /readyz, public, codes only (decision 0017,
section 3.6).

No ``need()``: a load balancer, a container runtime or systemd asks without a token. They say
nothing but a status and the codes of ``ops.health``, on both listeners."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from jigworks.service.ops import health

FailCode = Literal["starting", "stopping", "index", "audit"]


class Health(BaseModel):
    ok: bool


class Readiness(BaseModel):
    ready: bool
    failing: list[FailCode]


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with
    (these two are public and declare none)."""
    r = APIRouter(tags=["health"])

    @r.get(
        "/healthz",
        response_model=Health,
        responses={503: {"model": Health, "description": "Stopping."}},
    )
    def healthz() -> JSONResponse:
        """Liveness: 200 while the daemon serves and isn't stopping, else 503. Public."""
        ok = health.healthy(daemon)
        return JSONResponse({"ok": ok}, status_code=200 if ok else 503)

    @r.get(
        "/readyz",
        response_model=Readiness,
        responses={503: {"model": Readiness, "description": "Not ready: the failing checks."}},
    )
    def readyz() -> JSONResponse:
        """Readiness: 200 once started, with the index answering and the audit log writable;
        else 503 and the failing checks' codes (``starting``, ``stopping``, ``index``,
        ``audit``). Public."""
        failing = health.readiness(daemon)
        return JSONResponse(
            {"ready": not failing, "failing": failing}, status_code=503 if failing else 200
        )

    return r
