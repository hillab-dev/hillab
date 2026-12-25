"""Managing who may do what: ``/access`` (decision 0043, section 4), except invitations.

On both listeners, so a coordinator nobody can log in to can still be managed on its host.
A grant that can't be recorded in the audit log isn't made; taking access away goes ahead, and
the caller hears (503) that it isn't recorded.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hillab import audit
from hillab.audit import AuditUnavailable, Subject
from hillab.home import repo_project
from hillab.principal import Principal
from hillab.service.auth import people, preview, roles
from hillab.service.auth.access import (
    PROJECT_ROLES,
    AccessData,
    AccessError,
    AccessFile,
    Grant,
    Role,
    Suspension,
    take_grant,
    why_unreadable,
)
from hillab.service.auth.known import Known, give, others, works
from hillab.util.text import esc

log = logging.getLogger("hillab.service.auth")

STATUS = {  # an AccessError's code -> its status; others are 422
    "no_grant": 404,
    "no_person": 404,
    "no_invite": 404,
    "not_suspended": 404,
    "last_admin": 409,
    "config_admin": 409,
}
HTTP_CODES = {401: "not_logged_in", 403: "forbidden", 503: "access_unreadable"}


class _AccessRoute(APIRoute):
    """Every error as ``{"error", "code"}``, and ``no-store`` on every response."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def wrapped(request: Request) -> Response:
            def failed(status: int, code: str, message: str) -> JSONResponse:
                return JSONResponse({"error": message, "code": code}, status_code=status)

            try:
                resp = await handler(request)
            except AccessError as e:
                resp = failed(STATUS.get(e.code, 422), e.code, str(e))
            except HTTPException as e:
                resp = failed(e.status_code, HTTP_CODES.get(e.status_code, "error"), str(e.detail))
            except RequestValidationError as e:
                why = "; ".join(
                    f"{'.'.join(map(str, x['loc'][1:]))}: {x['msg']}" for x in e.errors()
                )
                resp = failed(422, "invalid", why)
            except AuditUnavailable as e:
                resp = failed(503, "audit_unavailable", f"audit_unavailable: nothing changed: {e}")
            except (ValidationError, OSError) as e:
                log.error("the access file can't be read or written: %s", why_unreadable(e))
                message = "the coordinator can't read or write its access file: see its log"
                resp = failed(503, "access_unreadable", message)
            resp.headers["Cache-Control"] = "no-store"
            return resp

        return wrapped


class GrantIn(BaseModel):
    """A role for someone: ``project`` with viewer, developer and maintainer, ``lab`` with
    lab-admin, neither with admin."""

    model_config = ConfigDict(extra="forbid")
    subject: str = Field(
        max_length=300,
        description="`github:alice`, `github:@org/team`, `github:id/<n>` or `*` (viewer only)",
    )
    role: Role
    project: str | None = None
    lab: str | None = None


class SuspendIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(None, max_length=500)


def _unrecorded(what: str, e: AuditUnavailable, **more: Any) -> JSONResponse:
    log.warning("%s, but that isn't in the audit log: %s", esc(what), e)
    message = f"audit_unavailable: {what}, but that isn't in the audit log: {e}"
    return JSONResponse({"error": message, "code": "not_recorded", **more}, status_code=503)


def _where(g: Grant | GrantIn) -> str:
    return f"{g.role} of {g.project or g.lab}" if g.project or g.lab else g.role


def router(daemon: Any, need: Callable[..., Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    config = getattr(daemon, "config", None)
    if config is not None and config.auth is None:
        return APIRouter()  # nobody logs in here
    r = APIRouter(route_class=_AccessRoute)
    manage = Depends(need("access.manage"))
    look = Depends(need("access.manage", refused=None))  # a refusal isn't audited: changes nothing
    suspending = Depends(need("access.manage", refused="access.suspended"))
    restoring = Depends(need("access.manage", refused="access.restored"))

    def change() -> Any:
        admins = daemon.config.auth is not None and bool(daemon.config.auth.admins)
        names = who_is_who()
        return AccessFile.at(daemon.home).change(
            config_admins=admins, works=lambda data, g: works(data, g, names, daemon.config)
        )

    def known(g: Grant | GrantIn) -> bool:
        cfg = daemon.config
        if g.project is not None:
            return g.project in map(repo_project, cfg.repos)
        return g.lab is None or g.lab in {lab.id for lab in cfg.labs}

    def who_is_who() -> Known:
        return Known(people.everyone(daemon.sessions), roles.Pins.at(daemon.home).load())

    def grant_of(body: GrantIn, who: Principal) -> Grant:
        """The grant a request asks for, checked as config's subjects are."""
        if why := roles.subject_problem(body.subject, daemon.config, star_ok=body.role == "viewer"):
            raise AccessError("bad_subject", why)
        want = (body.role in PROJECT_ROLES, body.role == "lab-admin")
        if (body.project is not None, body.lab is not None) != want:
            what = "a project and no lab" if want[0] else "a lab and no project" if want[1] else ""
            raise AccessError("bad_place", f"{body.role} needs {what or 'no project and no lab'}")
        if not known(body):
            kind, name = ("project", body.project) if body.project else ("lab", body.lab)
            raise AccessError(f"unknown_{kind}", f"config.yaml has no {kind} {name!r}")
        return Grant(**body.model_dump(), by=who.name, by_id=who.id)

    @r.get("/access")
    def access_get(who: Principal = manage) -> dict[str, Any]:
        """Every grant, and what one can be for: ``projects``, ``labs``, and the ``groups``
        (teams, orgs and groups) people had at their last login. A grant's ``known`` is false
        when config no longer has its project or lab: it gives nothing. ``config_admins`` are
        the admins ``auth.admins`` names, who can be changed only there."""
        cfg = daemon.config
        groups = {
            f"{p['provider']}:@{name}"
            for p in people.everyone(daemon.sessions)
            for name, _ in people.principal(p).groups
        }
        return {
            "grants": [
                {**g.model_dump(), "known": known(g)} for g in daemon.sessions.access().grants
            ],
            "projects": [
                {"id": repo_project(repo), "url": repo.url, "policy": repo.policy.model_dump()}
                for repo in cfg.repos
            ],
            "labs": [{"id": lab.id, "projects": lab.projects} for lab in cfg.labs],
            "config_admins": [{"subject": s, "path": path} for path, s in roles.admin_paths(cfg)],
            "groups": sorted(
                g for g in groups if roles.subject_problem(g, cfg, star_ok=False) is None
            ),
        }

    @r.post("/access/preview")
    def access_preview(body: GrantIn, who: Principal = look) -> dict[str, Any]:
        """What a grant would change, without making it: ``gains`` and ``loses``, a sentence
        for each thing. For someone known here, their other roles count: they gain only what they
        couldn't do already. ``replaces_all``: every grant it would replace, highest role first;
        ``replaces``: the first of them, or null. ``still``: a sentence for each higher role they
        keep there, from a team, a group or being an admin, which this grant doesn't lower.
        ``suspended``: they are now, so nothing here applies until they're restored."""
        cfg, known_people = daemon.config, who_is_who()
        now = daemon.sessions.access()
        then = now.model_copy(update={"grants": list(now.grants)})
        new, old = give(then, grant_of(body, who), known_people)
        pins = roles.PinsSnapshot.at(daemon.home)

        def found(access: AccessData) -> list[roles.Grant]:
            if someone is None:
                return roles.of_subject(new.subject, cfg, access)
            return roles.explain(someone, cfg, pins, access).grants

        someone: Principal | None = None
        if new.subject != "*" and roles.parse_subject(new.subject).kind == "id":
            row = known_people.row(new.subject)
            provider, _, ident = new.subject.partition(":id/")
            someone = (
                people.principal(row)
                if row is not None
                else Principal(
                    kind="person",
                    id=new.subject,
                    name=new.label or new.subject,
                    provider=provider,
                    login=new.label.partition(":")[2] if new.label else None,
                    subject=ident,
                )
            )
        base = someone or Principal(kind="person", id=new.subject, name=new.subject)
        after = found(then)
        labs = {s.lab for s in daemon.inventory.stations if s.lab} if daemon.inventory else ()
        gains, loses = preview.difference(
            roles.with_roles(base, found(now)), roles.with_roles(base, after), cfg, labs
        )
        return {
            "gains": gains,
            "loses": loses,
            "replaces": old[0].model_dump() if old else None,
            "replaces_all": [g.model_dump() for g in old],
            "still": preview.still(after, new),
            "suspended": now.suspension(new.subject) is not None,
        }

    @r.post("/access/grants", status_code=201)
    def access_grant(body: GrantIn, who: Principal = manage) -> dict[str, Any]:
        """Give a role, in place of every one that names the same person there, by id or by
        login. Someone known here is stored by their id. Roles from their teams and groups stay.
        It applies from their next request. If the audit log can't record it, nothing changes
        (503)."""
        asked, known_people = grant_of(body, who), who_is_who()
        with change() as data:
            new, old = give(data, asked, known_people)
            audit.emit(
                "access.granted",
                actor=who,
                subject=Subject("person", new.subject),
                project=new.project,
                lab=new.lab,
                grant=new.id,
                role=new.role,
                label=new.label,
                replaces=", ".join(sorted({g.role for g in old})) or None,
            )
        return new.model_dump()

    @r.delete("/access/grants/{grant_id}")
    def access_remove(grant_id: str, who: Principal = manage) -> Any:
        """Take a role away, from their next request. The last admin can't go while
        ``auth.admins`` names none (409 ``last_admin``). A removal the audit log can't record
        still happens: 503 ``not_recorded``. ``still``: a sentence for each other grant of
        their own that names them there, by id or by login, and stays."""
        with change() as data:
            old = take_grant(data, grant_id)
            left = others(data, old, who_is_who())
        still = [f"Still {_where(g)}, through the grant to {g.subject}" for g in left]
        try:
            audit.emit(
                "access.removed",
                actor=who,
                subject=Subject("person", old.subject),
                project=old.project,
                lab=old.lab,
                grant=old.id,
                role=old.role,
                label=old.label,
            )
        except AuditUnavailable as e:
            return _unrecorded(
                f"{old.label or old.subject} is no longer {_where(old)}", e, still=still
            )
        return {"ok": True, "still": still}

    @r.post("/access/people/{person}/suspend")
    def access_suspend(
        person: str,
        body: SuspendIn | None = None,
        who: Principal = suspending,
    ) -> Any:
        """Suspend someone who has logged in: their sessions end, and their logins and requests
        are refused whatever roles they have. ``person``: their id, with ``~`` for ``/``. An
        admin named in config can't be suspended (409 ``config_admin``), nor the last admin (409
        ``last_admin``). A suspension the audit log can't record still happens: 503
        ``not_recorded``."""
        rows = {p["id"]: p for p in people.everyone(daemon.sessions)}
        row = rows.get(named(rows, person) or "")
        if row is None:
            raise AccessError("no_person", f"nobody with the id {person} has logged in")
        p = people.principal(row)
        if roles.is_config_admin(p, daemon.config, roles.PinsSnapshot.at(daemon.home)):
            raise AccessError(
                "config_admin",
                f"{p.name} is an admin in config.yaml: take them out of auth.admins and restart "
                "the coordinator first",
            )
        reason = (body.reason or "").strip() or None if body is not None else None
        with change() as data:
            data.suspended[:] = [s for s in data.suspended if s.person_id != p.id]
            data.suspended.append(
                Suspension(person_id=p.id, label=p.name, reason=reason, by=who.name, by_id=who.id)
            )
        # after the file says so: a login finishing now sees that, or is ended here
        n = daemon.sessions.revoke_person(row["provider"], row["subject"])
        try:
            audit.emit(
                "access.suspended",
                actor=who,
                subject=Subject("person", p.id),
                person=p.name,
                reason=reason,
                sessions_ended=n,
            )
        except AuditUnavailable as e:
            return _unrecorded(f"{p.name} is suspended", e, sessions_ended=n)
        return {"sessions_ended": n}

    @r.post("/access/people/{person}/restore")
    def access_restore(
        person: str,
        who: Principal = restoring,
    ) -> dict[str, Any]:
        """Lift a suspension: they may log in again, with the roles they have now. Sessions from
        before stay ended. If the audit log can't record it, nothing changes (503)."""
        with change() as data:
            ident = named((s.person_id for s in data.suspended), person)
            s = data.suspension(ident) if ident is not None else None
            if s is None:
                raise AccessError("not_suspended", f"{person} isn't suspended")
            data.suspended.remove(s)
            # whoever suspended them (the CLI, say, with no daemon running), nothing from before
            # comes back; no new session can start until this is written
            provider, _, subject = s.person_id.partition(":id/")
            daemon.sessions.revoke_person(provider, subject)
            audit.emit(
                "access.restored",
                actor=who,
                subject=Subject("person", s.person_id),
                person=s.label,
            )
        return {"ok": True}

    def named(ids: Any, person: str) -> str | None:
        try:
            return people.by_path(ids, person)
        except ValueError as e:
            raise AccessError("ambiguous_person", str(e)) from None

    return r
