"""Managing who may do what: ``/access`` (decision 0043, section 4), except invitations.

On both listeners, so a coordinator nobody can log in to can still be managed on its host.
A grant that can't be recorded in the audit log isn't made; taking access away goes ahead, and
the caller hears (503) that it isn't recorded.

A project's maintainers may use the routes about grants for its viewers and developers (section 9):
``policy.check_give`` decides, and again under the file's lock by the roles they have then. They're
told only what the grants in their project say.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hillab import audit, policy
from hillab.api.tokens import TokenEntry, TokenRegistry, audit_revoked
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
    admins_there,
    check_admin_left,
    take_grant,
    why_unreadable,
)
from hillab.service.auth.known import Known, give, others, works
from hillab.util.text import esc
from hillab.util.urls import public_url

log = logging.getLogger("hillab.service.auth")

STATUS = {  # an AccessError's code -> its status; others are 422
    "no_grant": 404,
    "no_person": 404,
    "no_invite": 404,
    "no_token": 404,
    "not_suspended": 404,
    "last_admin": 409,
    "config_admin": 409,
}
ROLES: tuple[Role, ...] = (*PROJECT_ROLES, "lab-admin", "admin")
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
            except policy.Forbidden as e:
                resp = failed(403, "forbidden", str(e))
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
                log.error(
                    "the access or tokens file can't be read or written: %s", why_unreadable(e)
                )
                message = "the coordinator can't read or write its files: see its log"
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
    project: str | None = Field(None, max_length=200)
    lab: str | None = Field(None, max_length=200)


class SuspendIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(None, max_length=500)
    revoke_tokens: bool = Field(False, description="Also revoke every token they made")
    dry_run: bool = Field(False, description="Say what it would do, and change nothing")


def _unrecorded(what: str, e: AuditUnavailable, **more: Any) -> JSONResponse:
    log.warning("%s, but that isn't in the audit log: %s", esc(what), e)
    message = f"audit_unavailable: {what}, but that isn't in the audit log: {e}"
    return JSONResponse({"error": message, "code": "not_recorded", **more}, status_code=503)


def _tokens(look: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """What ``look`` says of someone's tokens; {} if their file can't be read. Access has been
    taken away by then, and that must not look as if it failed."""
    try:
        return look()
    except (OSError, ValueError) as e:
        log.error("tokens.json can't be read: %s", type(e).__name__)  # e may quote it
        return {}


def _tokens_unreadable(what: str, more: dict[str, Any]) -> JSONResponse:
    message = (
        f"{what}, but the coordinator can't read its tokens, so any they made may still work:"
        " see its log"
    )
    return JSONResponse({"error": message, "code": "tokens_unreadable", **more}, status_code=503)


@contextmanager
def audited_refusals(
    kind: str,
    who: Principal,
    subject: Subject | None = None,
    *,
    project: str | None = None,
    lab: str | None = None,
) -> Iterator[None]:
    """A Forbidden from the block is audited as ``kind``, ``outcome: refused``, as ``need`` does
    its own refusals."""
    try:
        yield
    except policy.Forbidden as e:
        policy.audit_refused(kind, who, subject, project, str(e), lab=lab)
        raise


def _where(g: Grant | GrantIn) -> str:
    return f"{g.role} of {g.project or g.lab}" if g.project or g.lab else g.role


def router(daemon: Any, need: Callable[..., Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    config = getattr(daemon, "config", None)
    if config is not None and config.auth is None:
        return APIRouter()  # nobody logs in here
    r = APIRouter(route_class=_AccessRoute)
    manage = Depends(need("access.project"))
    look = Depends(need("access.project", refused=None))  # a refusal isn't audited: changes nothing
    suspending = Depends(need("access.manage", refused="access.suspended"))
    restoring = Depends(need("access.manage", refused="access.restored"))

    def change() -> Any:
        admins = daemon.config.auth is not None and bool(daemon.config.auth.admins)
        return AccessFile.at(daemon.home).change(config_admins=admins, works=can_enter())

    def can_enter() -> Callable[[AccessData, Grant], bool]:
        names: list[Known] = []

        def check(data: AccessData, g: Grant) -> bool:
            if not names:  # read only if there's an admin grant to judge
                names.append(who_is_who())
            return works(data, g, names[0], daemon.config)

        return check

    @contextmanager
    def trying() -> Iterator[AccessData]:
        """As ``change``, on a copy that isn't written: for a dry run."""
        data = daemon.sessions.access().model_copy(deep=True)
        lets_in = can_enter()
        had = admins_there(data, lets_in)
        yield data
        if not daemon.config.auth.admins:
            check_admin_left(had, data, lets_in)

    def known(g: Grant | GrantIn) -> bool:
        cfg = daemon.config
        if g.project is not None:
            return g.project in map(repo_project, cfg.repos)
        return g.lab is None or g.lab in {lab.id for lab in cfg.labs}

    def who_is_who() -> Known:
        return Known(people.everyone(daemon.sessions), roles.Pins.at(daemon.home).load())

    def delegated(who: Principal) -> bool:
        """A maintainer, not someone who manages everyone's access."""
        return not policy.may(who, "access.manage")

    def grant_of(body: GrantIn, who: Principal) -> Grant:
        """The grant a request asks for, checked as config's subjects are."""
        policy.check_give(who, body.role, body.project, body.lab)
        if why := roles.subject_problem(body.subject, daemon.config, star_ok=body.role == "viewer"):
            unstable = roles.is_unstable_login(body.subject, daemon.config)
            raise AccessError("unstable_login" if unstable else "bad_subject", why)
        want = (body.role in PROJECT_ROLES, body.role == "lab-admin")
        if (body.project is not None, body.lab is not None) != want:
            why = (
                f"{body.role} is a role in a project: name the project, no lab"
                if want[0]
                else "lab-admin is a role in a lab: name the lab, no project"
                if want[1]
                else "an admin may do everything: name no project and no lab"
            )
            raise AccessError("bad_place", why)
        if not known(body):
            kind, name = ("project", body.project) if body.project else ("lab", body.lab)
            raise AccessError(f"unknown_{kind}", f"config.yaml has no {kind} {name!r}")
        return Grant(**body.model_dump(), by=who.name, by_id=who.id)

    def projects() -> list[dict[str, Any]]:
        return [
            {
                "id": repo_project(repo),
                "url": public_url(repo.url),
                "policy": repo.policy.model_dump(),
            }
            for repo in daemon.config.repos
        ]

    @r.get("/access")
    def access_get(who: Principal = manage) -> dict[str, Any]:
        """Every grant, and what one can be for: ``projects``, ``labs``, and the ``groups``
        (teams, orgs and groups) people had at their last login. A grant's ``known`` is false
        when config no longer has its project or lab: it gives nothing. ``config_admins`` are
        the admins ``auth.admins`` names, who can be changed only there. ``roles``: those the
        caller may give and take away; a grant's ``changeable``, whether it's one of them.

        A maintainer (``all`` is false) gets the projects they maintain, with their grants;
        ``groups`` are then those with a grant there, and ``labs`` and ``config_admins`` are
        empty."""
        cfg = daemon.config
        if delegated(who):
            mine = policy.visible(who, "access.project", config=cfg).projects or ()
            grants = [g for g in daemon.sessions.access().grants if g.project in mine]
            return {
                "all": False,
                "roles": [r for r in ROLES if r in policy.DELEGATED],
                "grants": [
                    {**g.model_dump(), "known": True, "changeable": g.role in policy.DELEGATED}
                    for g in grants
                ],
                "projects": [p for p in projects() if p["id"] in mine],
                "labs": [],
                "config_admins": [],
                "groups": sorted({g.subject for g in grants if ":@" in g.subject}),
            }
        groups = {
            f"{p['provider']}:@{name}"
            for p in people.everyone(daemon.sessions)
            for name, _ in people.principal(p).groups
        }
        return {
            "all": True,
            "roles": list(ROLES),
            "grants": [
                {**g.model_dump(), "known": known(g), "changeable": True}
                for g in daemon.sessions.access().grants
            ],
            "projects": projects(),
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
        ``suspended``: they are now, so nothing here applies until they're restored.

        For a maintainer, only the grants in that project that name the subject count: ``still``
        is always empty and ``suspended`` always null, since what else is so of the person is
        not theirs to know."""
        asked = grant_of(body, who)
        if delegated(who):
            return project_preview(asked)
        cfg, known_people = daemon.config, who_is_who()
        now = daemon.sessions.access()
        then = now.model_copy(update={"grants": list(now.grants)})
        new, old = give(then, asked, known_people)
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

    def project_preview(asked: Grant) -> dict[str, Any]:
        """A preview from the project's own grants alone."""
        cfg = daemon.config.model_copy(
            update={"auth": daemon.config.auth.model_copy(update={"admins": []})}
        )
        grants = [g for g in daemon.sessions.access().grants if g.place == asked.place]
        now, then = AccessData(grants=grants), AccessData(grants=list(grants))
        new, old = give(then, asked, Known(), delegated=True)
        base = Principal(kind="person", id=new.subject, name=new.subject)
        gains, loses = preview.difference(
            roles.with_roles(base, roles.of_subject(new.subject, cfg, now)),
            roles.with_roles(base, roles.of_subject(new.subject, cfg, then)),
            cfg,
        )
        return {
            "gains": gains,
            "loses": loses,
            "replaces": old[0].model_dump() if old else None,
            "replaces_all": [g.model_dump() for g in old],
            "still": [],
            "suspended": None,
        }

    @r.post("/access/grants", status_code=201)
    def access_grant(body: GrantIn, who: Principal = manage) -> dict[str, Any]:
        """Give a role, in place of every one that names the same person there, by id or by
        login. Someone known here is stored by their id. Roles from their teams and groups stay.
        It applies from their next request. If the audit log can't record it, nothing changes
        (503).

        A maintainer may make viewers and developers of their projects, and gets 403 for anything
        else, a grant that would replace a maintainer's included. The subject is then stored as
        given, unless a grant in that project already has their id."""
        with audited_refusals(
            "access.granted",
            who,
            Subject("person", body.subject),
            project=body.project,
            lab=body.lab,
        ):
            asked = grant_of(body, who)
            known_people = Known() if delegated(who) else who_is_who()
            with change() as data:
                now = daemon.sessions.again(who, data)
                policy.check_give(now, asked.role, asked.project, asked.lab)
                new, old = give(
                    data, asked, known_people, delegated=delegated(who) or delegated(now)
                )
                granted(new, old, who)
        return new.model_dump()

    def granted(new: Grant, old: list[Grant], who: Principal) -> None:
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

    @r.delete("/access/grants/{grant_id}")
    def access_remove(
        grant_id: str,
        also: list[str] = Query([], description="More grants there, to take with it"),  # noqa: B008
        dry_run: bool = Query(False, description="Say what it would do, and change nothing"),
        who: Principal = manage,
    ) -> Any:
        """Take a role away, from their next request. ``also`` names more grants there, such as
        one by a person's login and one by their id: all of them go, or none if one can't. The
        last admin can't go while ``auth.admins`` names none (409 ``last_admin``). A removal the audit log can't record
        still happens: 503 ``not_recorded``. ``still``: a sentence for each other
        grant of their own that names them there, by id or by login, and stays. ``tokens``: if
        it takes away someone's last admin role, the tokens they made that still work. With
        ``dry_run`` nothing changes, and for a team's or group's grant ``people`` are those seen
        here whose role there it would change, as of their last login: ``was`` and ``now``, null
        for none. ``people`` is null for a maintainer.

        A maintainer may take away viewer and developer in their projects (403 for any other
        grant, or one that isn't there)."""
        with (
            audited_refusals("access.removed", who, Subject("grant", grant_id)),
            trying() if dry_run else change() as data,
        ):
            now, ids = daemon.sessions.again(who, data), list(dict.fromkeys([grant_id, *also]))
            for ident in ids:
                g = data.grant(ident)
                if delegated(now) and not (g and policy.may_give(now, g.role, g.project, g.lab)):
                    raise policy.Forbidden(
                        f"there's no grant {ident} that {now.name} may take away: it may be gone"
                        " already, or only an admin can take it away"
                    )
            # with the admissions: a guest's grants elsewhere give nothing, before or after
            was = AccessData(grants=list(data.grants), admitted=list(data.admitted))
            taken = [take_grant(data, ident) for ident in ids]
            old = taken[0]
            if any(g.place != old.place for g in taken):
                raise AccessError("bad_place", "the grants in also must be in the same place")
            after = AccessData(grants=list(data.grants), admitted=was.admitted)
            if delegated(now):  # by what the project's own grants say of who is who
                here = AccessData(grants=[g for g in data.grants if g.place == old.place])
                left_there = [others(here, g, Known()) for g in taken]
            else:
                known_people = who_is_who()
                left_there = [others(data, g, known_people) for g in taken]
            stay = {g.id: g for found in left_there for g in found}.values()
        still = [f"Still {_where(g)}, through the grant to {g.subject}" for g in stay]

        def left() -> dict[str, Any]:
            return left_by_admins(was, after) if old.role == "admin" else {"tokens": []}

        if dry_run:
            lost = None if delegated(now) else people_changed(old, was, after)
            return {"ok": True, "dry_run": True, "still": still, "people": lost, **left()}
        what = f"{old.label or old.subject} is no longer {_where(old)}"
        try:
            for g in taken:
                audit.emit(
                    "access.removed",
                    actor=who,
                    subject=Subject("person", g.subject),
                    project=g.project,
                    lab=g.lab,
                    grant=g.id,
                    role=g.role,
                    label=g.label,
                )
        except AuditUnavailable as e:
            return _unrecorded(what, e, still=still, **_tokens(left))
        more = {"still": still, **_tokens(left)}
        return _tokens_unreadable(what, more) if "tokens" not in more else {"ok": True, **more}

    def people_changed(old: Grant, was: AccessData, now: AccessData) -> list[dict[str, Any]]:
        if roles.parse_subject(old.subject).kind != "group":
            return []
        rows = people.everyone(daemon.sessions)
        return people.changed_there(rows, daemon.config, daemon.home, was, now, old.place)

    def left_by_admins(was: AccessData, now: AccessData) -> dict[str, Any]:
        store = TokenRegistry(daemon.home.tokens)
        found = people.left_by_admins(
            store, people.everyone(daemon.sessions), daemon.config, daemon.home, was, now
        )
        return {"tokens": [t.brief() for t in found]}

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
        ``not_recorded``.

        ``tokens``: those they made, or made with one they made, that still work: a suspension
        doesn't stop them, so revoke them with ``revoke_tokens`` or one by one. ``paused_tokens``:
        their personal tokens, which work again if they're restored. ``expired_tokens``: those of
        either kind that have expired. ``revoke_tokens`` revokes all three. ``tokens_revoked``:
        what it revoked. With ``dry_run`` nothing changes, and
        ``sessions_ended`` is how many would end."""
        body = body or SuspendIn.model_validate({})
        store = TokenRegistry(daemon.home.tokens)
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
        reason = (body.reason or "").strip() or None

        def answer(ended: int, revoked: list[TokenEntry]) -> dict[str, Any]:
            left, paused, expired = store.made_by(p.id)
            return {
                "sessions_ended": ended,
                "tokens": [t.brief() for t in left],
                "paused_tokens": [t.brief() for t in paused],
                "expired_tokens": [t.brief() for t in expired],
                "tokens_revoked": [t.brief() for t in revoked],
            }

        with (
            audited_refusals("access.suspended", who, Subject("person", p.id)),
            trying() if body.dry_run else change() as data,
        ):
            policy.check(daemon.sessions.again(who, data), "access.manage")
            data.suspended[:] = [s for s in data.suspended if s.person_id != p.id]
            data.suspended.append(
                Suspension(person_id=p.id, label=p.name, reason=reason, by=who.name, by_id=who.id)
            )
        if body.dry_run:
            n = daemon.sessions.count(row["provider"], row["subject"])
            return {**answer(n, []), "dry_run": True}
        # after the file says so: a login finishing now sees that, or is ended here
        n = daemon.sessions.revoke_person(row["provider"], row["subject"])
        gone: list[TokenEntry] = []
        try:
            if body.revoke_tokens:
                gone = store.revoke_made_by(p.id)
        except (OSError, ValueError) as e:
            log.error("the tokens of %s can't be revoked: %s", esc(p.name), type(e).__name__)
        unrecorded = audit_revoked(gone, who)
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
            unrecorded = e
        more = _tokens(lambda: answer(n, gone)) or {"sessions_ended": n}
        if unrecorded is not None:
            return _unrecorded(f"{p.name} is suspended", unrecorded, **more)
        return more if "tokens" in more else _tokens_unreadable(f"{p.name} is suspended", more)

    @r.post("/access/people/{person}/restore")
    def access_restore(
        person: str,
        who: Principal = restoring,
    ) -> dict[str, Any]:
        """Restore someone who is suspended: they can log in again, with the roles they have now.
        Sessions from before stay ended. If the audit log can't record it, nothing changes (503)."""
        with audited_refusals("access.restored", who), change() as data:
            policy.check(daemon.sessions.again(who, data), "access.manage")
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
