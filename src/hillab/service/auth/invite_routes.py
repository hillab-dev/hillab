"""``/access/invites``: an admin makes, lists and cancels invitations (decision 0043, section 4).

The invited person's pages are login pages: ``routes.py``. Errors are ``/access``'s own.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from hillab.principal import Principal
from hillab.service.auth import invites
from hillab.service.auth.access import AccessFile, Role
from hillab.service.auth.access_routes import _AccessRoute, _unrecorded


class InviteIn(BaseModel):
    """A role for whoever accepts: ``project`` with viewer, developer and maintainer, ``lab``
    with lab-admin. ``note``, for admins only: who it's for."""

    model_config = ConfigDict(extra="forbid")
    role: Role  # admin is refused, with a reason
    project: str | None = None
    lab: str | None = None
    note: str | None = Field(None, max_length=invites.NOTE_MAX)


def router(daemon: Any, need: Callable[..., Callable[..., Any]], *, tcp: bool) -> APIRouter:
    config = getattr(daemon, "config", None)
    if config is not None and config.auth is None:
        return APIRouter()  # nobody logs in here
    r = APIRouter(route_class=_AccessRoute)
    manage = Depends(need("access.manage"))
    creating = Depends(need("access.manage", refused="invite.created"))
    cancelling = Depends(need("access.manage", refused="invite.cancelled"))

    def file() -> AccessFile:
        return AccessFile.at(daemon.home)

    @r.get("/access/invites")
    def invites_list(who: Principal = manage) -> list[dict[str, Any]]:
        """The open invitations, newest first: never their links, which are shown only once."""
        return [invites.invite_json(i) for i in invites.open_invites(file(), daemon.config)]

    @r.post("/access/invites", status_code=201)
    def invites_create(body: InviteIn, who: Principal = creating) -> dict[str, Any]:
        """Make a link that gives one role to whoever accepts it first, within 7 days, even if
        the provider's allow-list wouldn't let them in. ``url`` is shown only in this answer.
        If the audit log can't record it, none is made (503)."""
        auth = daemon.config.auth
        if auth is None:
            raise HTTPException(404, "login isn't configured")
        made, secret = invites.create(file(), daemon.config, who, **body.model_dump())
        return {**invites.invite_json(made), "url": invites.link(auth.public_url, secret)}

    @r.delete("/access/invites/{invite_id}")
    def invites_cancel(invite_id: str, who: Principal = cancelling) -> Any:
        """Cancel an invitation: its link stops working at once, also for someone who is
        logging in with it now. One the audit log can't record is still cancelled: 503
        ``not_recorded``."""
        unrecorded = invites.cancel(file(), daemon.config, who, invite_id)
        if unrecorded is not None:
            return _unrecorded(f"invitation {invite_id} is cancelled", unrecorded)
        return {"ok": True}

    return r
