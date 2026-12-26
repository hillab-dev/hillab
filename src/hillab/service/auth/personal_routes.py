"""``/auth/tokens``: the caller's own personal tokens (decision 0043, section 11).

For a person who logged in lately, not for a token of any kind: a stolen one can't make itself
another. Admins see everyone's under ``/tokens``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from hillab import policy
from hillab.api.tokens import (
    MAX_DAYS,
    TokenEntry,
    TokenRegistry,
    audit_created,
    audit_revoked,
)
from hillab.home import auth_days
from hillab.principal import Principal
from hillab.service.auth.access import AccessError
from hillab.service.auth.access_routes import _AccessRoute, _unrecorded, audited_refusals


class PersonalToken(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(
        pattern=r"^[^\x00-\x1f\x7f]{1,100}$", description="What uses it, e.g. laptop or notebook"
    )
    scopes: list[str] = Field(description="Some of read, submit, lab")
    labs: list[str] | None = Field(None, description="Restrict it to these labs' stations")
    projects: list[str] | None = Field(None, description="Restrict it to these projects")
    expires_in_days: int | None = Field(
        None,
        ge=1,
        le=MAX_DAYS,
        description="At most ``auth.personal_token_max_days``. Default: ``auth.personal_token_days``",
    )

    @field_validator("expires_in_days")
    @classmethod
    def _expires(cls, v: int | None) -> int:
        if v is None:  # said, not left out
            raise ValueError("a personal token always expires")
        return v


def _view(t: TokenEntry) -> dict[str, Any]:
    return {k: v for k, v in t.view().items() if k not in ("owner", "created_by")}


def router(daemon: Any, need: Callable[..., Callable[..., Any]], *, tcp: bool) -> APIRouter:
    config = getattr(daemon, "config", None)
    if not tcp or config is None or config.auth is None:
        return APIRouter()  # nobody logs in here
    r = APIRouter(route_class=_AccessRoute)
    own = Depends(need("tokens.own"))

    def person(who: Principal) -> Principal:
        if who.kind != "person":
            raise HTTPException(403, "personal tokens belong to a person: log in to manage yours")
        return who

    def store() -> TokenRegistry:
        return TokenRegistry(daemon.home.tokens)

    @r.get("/auth/tokens")
    def tokens(who: Principal = own) -> list[dict[str, Any]]:
        """Your personal tokens, expired ones too until you revoke them. Never their secrets."""
        me = person(who).id
        return [_view(t) for t in store().list() if t.owner is not None and t.owner.id == me]

    @r.post("/auth/tokens", status_code=201)
    def create(body: PersonalToken, who: Principal = own) -> Any:
        """Make a personal token. The answer has its ``secret``, shown once.

        On every request it may do what you may at that moment, within its scopes, labs and
        projects. Restricted to projects, it doesn't act as a lab's admin unless it lists labs
        too; restricted to labs, it acts for no project unless it lists some. It can't do what
        needs a recent login (approve, override, manage secrets, access, tokens or sessions, read
        the audit log). It stops working (401, with the reason) while you're suspended, have no
        role or may not log in, and when you haven't logged in for
        ``auth.personal_token_login_days``. 50 at most."""
        person(who)
        for what, names in (("project", body.projects), ("lab", body.labs)):
            for name in names or ():
                if not policy.may(who, "read", **{what: name}, config=daemon.config):
                    raise AccessError(f"no_{what}", f"you have no role that covers {what} {name!r}")

        days = auth_days(daemon.config)

        def record(t: TokenEntry) -> None:
            # as they are now: suspended since this request came in, say
            now = daemon.sessions.again(who, daemon.sessions.access())
            policy.check(now, "tokens.own", config=daemon.config)
            audit_created(t, who)

        try:
            with audited_refusals("token.created", who):
                entry, secret = store().create(
                    body.name,
                    body.scopes,
                    labs=body.labs,
                    projects=body.projects,
                    expires_in=timedelta(days=body.expires_in_days or days["personal_token"]),
                    personal_max_days=days["personal_token_max"],
                    by=who,
                    personal=True,
                    record=record,
                )
        except (AccessError, ValidationError):
            raise  # a damaged tokens.json: never quote it
        except ValueError as e:
            raise AccessError("bad_token", str(e)) from None
        return JSONResponse({**_view(entry), "secret": secret}, status_code=201)

    @r.delete("/auth/tokens/{token_id}")
    def revoke(token_id: str, who: Principal = own) -> Any:
        """Revoke one of your personal tokens. One the audit log can't record is still revoked:
        503 ``not_recorded``."""
        gone = store().revoke(token_id, by_name=False, owner=person(who).id)
        if not gone:
            raise AccessError("no_token", f"you have no personal token {token_id}")
        if (why := audit_revoked(gone, who)) is not None:
            return _unrecorded(f"token {token_id} is revoked", why)
        return {"ok": True}

    return r
