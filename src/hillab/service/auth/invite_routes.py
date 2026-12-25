"""``/access/invites``: an admin makes, lists and cancels invitations (decision 0043, section 4).

The invited person's pages are login pages: ``routes.py``. Every answer is ``no-store``: one
holds the link.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from hillab.principal import Principal
from hillab.service.auth import invites
from hillab.service.auth.access import AccessError, AccessFile

STATUS = {"no_invite": 404}  # an AccessError's code; 400 for the rest


class InviteRequest(BaseModel):
    """``project`` for viewer, developer and maintainer; ``lab`` for lab-admin."""

    model_config = ConfigDict(extra="forbid")
    role: Literal["viewer", "developer", "maintainer", "lab-admin", "admin"]  # admin: refused
    project: str | None = None
    lab: str | None = None
    note: str | None = Field(default=None, max_length=invites.NOTE_MAX)


def router(daemon: Any, need: Callable[..., Callable[..., Any]]) -> APIRouter:
    from hillab.service.auth.routes import _AuthRoute

    config = getattr(daemon, "config", None)
    if config is None or config.auth is None:
        return APIRouter()
    r = APIRouter(route_class=_AuthRoute)
    manage = Depends(need("access.manage"))
    may_create = Depends(need("access.manage", refused="invite.created"))
    may_cancel = Depends(need("access.manage", refused="invite.cancelled"))

    def file() -> AccessFile:
        return AccessFile.at(daemon.home)

    def refused(e: AccessError) -> JSONResponse:
        return JSONResponse({"error": str(e), "code": e.code}, STATUS.get(e.code, 400))

    @r.get("/access/invites")
    def invites_list(who: Principal = manage) -> list[dict[str, Any]]:
        """The open invitations, newest first: never their links, which are shown only once."""
        return [invites.invite_json(i) for i in invites.open_invites(file(), daemon.config)]

    @r.post("/access/invites", status_code=201, response_model=None)
    def invites_create(
        body: InviteRequest,
        who: Principal = may_create,
    ) -> Any:
        """Make a link that gives one role to whoever accepts it first, within 7 days, even if
        the provider's allow-list wouldn't let them in. ``url`` is shown only in this answer.
        ``note`` is for admins: who it's for."""
        auth = daemon.config.auth
        if auth is None:
            raise HTTPException(404, "login isn't configured")
        try:
            made, secret = invites.create(
                file(),
                daemon.config,
                who,
                role=body.role,
                project=body.project,
                lab=body.lab,
                note=body.note,
            )
        except AccessError as e:
            return refused(e)
        return {**invites.invite_json(made), "url": invites.link(auth.public_url, secret)}

    @r.delete("/access/invites/{invite_id}", response_model=None)
    def invites_cancel(
        invite_id: str,
        who: Principal = may_cancel,
    ) -> Any:
        """Cancel an invitation: its link stops working at once, also for someone who is
        logging in with it now."""
        try:
            unrecorded = invites.cancel(file(), daemon.config, who, invite_id)
        except AccessError as e:
            return refused(e)
        if unrecorded is not None:
            from hillab.service.auth.routes import _unrecorded

            what = f"invitation {invite_id}"
            return JSONResponse({"error": _unrecorded(what, unrecorded)}, 503)
        return {"ok": True}

    return r
