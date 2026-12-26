"""``/access/invites``: making, listing and cancelling invitations (decision 0043, sections 4 and
9): an admin's any, a maintainer's for viewers and developers of their projects.

The invited person's pages are login pages: ``routes.py``. Errors are ``/access``'s own.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from hillab.audit import Subject
from hillab.principal import Principal
from hillab.service.auth import invites
from hillab.service.auth.access import AccessFile, Role
from hillab.service.auth.access_routes import _AccessRoute, _unrecorded, audited_refusals


class InviteIn(BaseModel):
    """A role for whoever accepts: ``project`` with viewer, developer and maintainer, ``lab``
    with lab-admin. ``note``: who it's for, for the people who may cancel it, never
    the invited person."""

    model_config = ConfigDict(extra="forbid")
    role: Role  # admin is refused, with a reason
    project: str | None = Field(None, max_length=200)
    lab: str | None = Field(None, max_length=200)
    note: str | None = Field(None, max_length=invites.NOTE_MAX)


def router(daemon: Any, need: Callable[..., Callable[..., Any]], *, tcp: bool) -> APIRouter:
    config = getattr(daemon, "config", None)
    if config is not None and config.auth is None:
        return APIRouter()  # nobody logs in here
    r = APIRouter(route_class=_AccessRoute)
    manage = Depends(need("access.project"))
    creating = Depends(need("access.project", refused="invite.created"))
    cancelling = Depends(need("access.project", refused="invite.cancelled"))

    def file() -> AccessFile:
        return AccessFile.at(daemon.home)

    @r.get("/access/invites")
    def invites_list(who: Principal = manage) -> list[dict[str, Any]]:
        """The open invitations, newest first: never their links, which are shown only once. A
        maintainer gets those for viewers and developers of their projects. ``works`` is false
        for one whose link is refused now, because whoever made it could no longer give that
        role; ``problem`` says why. It works again if they can again."""
        return invites.open_invites(file(), daemon.config, who, daemon.sessions)

    @r.post("/access/invites", status_code=201)
    def invites_create(body: InviteIn, who: Principal = creating) -> dict[str, Any]:
        """Make a link that gives one role to whoever accepts it first, within
        ``auth.invite_days``, even if the provider's allow-list wouldn't let them in. ``url`` is shown only in this answer.
        If the audit log can't record it, none is made (503). A maintainer may invite viewers and
        developers to their projects (403 for anything else); in other projects, someone the
        allow-list refuses who comes in that way doesn't count as "everyone who can log in"."""
        auth = daemon.config.auth
        if auth is None:
            raise HTTPException(404, "login isn't configured")
        with audited_refusals("invite.created", who, project=body.project, lab=body.lab):
            made, secret = invites.create(
                file(), daemon.config, who, **body.model_dump(), table=daemon.sessions
            )
        return {**invites.invite_json(made), "url": invites.link(auth.public_url, secret)}

    @r.delete("/access/invites/{invite_id}")
    def invites_cancel(invite_id: str, who: Principal = cancelling) -> Any:
        """Cancel an invitation: its link stops working at once, also for someone who is
        logging in with it now. One the audit log can't record is still cancelled: 503
        ``not_recorded``. A maintainer may cancel those they're shown (403 for others)."""
        with audited_refusals("invite.cancelled", who, Subject("invite", invite_id)):
            unrecorded = invites.cancel(file(), daemon.config, who, invite_id, daemon.sessions)
        if unrecorded is not None:
            return _unrecorded(f"invitation {invite_id} is cancelled", unrecorded)
        return {"ok": True}

    return r
