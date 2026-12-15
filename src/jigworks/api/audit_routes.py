"""The audit log over HTTP: GET /audit (decision 0016, section 6.3). Stream A."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from jigworks.principal import Principal
from jigworks.service.audit.query import MAX_LIMIT, Filters, parse_time


class AuditPage(BaseModel):
    events: list[dict[str, Any]]
    next: str | None = None


def visible_filter(
    principal: Principal,
) -> tuple[tuple[str, ...] | None, tuple[str, ...] | None, bool]:
    """Which events ``principal`` may read: ``(labs, projects, admin_only_ok)``. An event is
    visible if its lab is in ``labs`` or its project in ``projects`` (None: any), or, with
    neither a lab nor a project (tokens, logins, config), if ``admin_only_ok``.

    The Unix socket and admins see everything. A token needs the ``admin`` scope (``need``
    refuses others before this runs). People's roles (lab-admins their labs, maintainers their
    projects) are stream C's to add here."""
    if principal.local or "admin" in principal.roles:
        return None, None, True
    if principal.kind == "token" and "admin" in principal.scopes:
        return None, None, True
    if principal.kind == "person":  # decision 0016, section 6.3: their labs' and projects' events
        labs = tuple(r.split(":", 1)[1] for r in principal.roles if r.startswith("lab-admin:"))
        projects = tuple(r.split(":", 1)[1] for r in principal.roles if r.startswith("maintainer:"))
        return labs, projects, False
    return (), (), False


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    r = APIRouter()
    audit_read = Depends(need("audit.read"))

    @r.get("/audit", response_model=AuditPage)
    def audit_log(
        since: str | None = Query(None, description="7d, 12h, or an ISO time"),
        until: str | None = Query(None, description="7d, 12h, or an ISO time (exclusive)"),
        kind: str | None = Query(None, description="A kind, or a glob: secret.*"),
        actor: str | None = Query(None, description="An actor's name or id"),
        run: str | None = None,
        station: str | None = None,
        lab: str | None = None,
        project: str | None = None,
        outcome: Literal["ok", "refused", "error"] | None = None,
        after: str | None = Query(None, description="Continue after this event id (`next`)"),
        limit: int = Query(100, ge=1, le=MAX_LIMIT),
        order: Literal["asc", "desc"] = Query("asc", description="desc: newest first"),
        principal: Principal = audit_read,
    ) -> AuditPage:
        """Audit events, oldest first, with the filters given; ``next`` continues the page.
        Only the events the caller may read."""
        from jigworks.service.audit.store import daemon_store

        try:
            f = Filters(
                since=parse_time(since),
                until=parse_time(until),
                kind=kind,
                actor=actor,
                run=run,
                station=station,
                lab=lab,
                project=project,
                outcome=outcome,
            )
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        store = daemon_store(daemon)
        found, nxt = store.query(
            f,
            visible=visible_filter(principal),
            after=after,
            limit=limit,
            newest=order == "desc",
        )
        return AuditPage(events=[json.loads(x) for x in found], next=nxt)

    return r
