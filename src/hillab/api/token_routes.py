"""API tokens over the API (decision 0043, section 4): the list, a new one, a revocation. What
``hil token`` does on the coordinator, for admins (``tokens.manage``, with a recent login) and
``admin`` tokens. A token can't make one that may do more than it can or lasts longer
(``policy.check_new_token``)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from hillab import policy
from hillab.api.tokens import (
    MAX_DAYS,
    CreatedBy,
    TokenEntry,
    TokenRegistry,
    audit_created,
    audit_revoked,
)
from hillab.audit import AuditUnavailable
from hillab.principal import Principal

log = logging.getLogger("hillab.api")


class TokenCreate(BaseModel):
    # a misspelt expires_in_days must not make a token that never expires
    model_config = ConfigDict(extra="forbid")
    name: str = Field(
        pattern=r"^[^\x00-\x1f\x7f]{1,100}$", description="Who or what uses it, e.g. ci or alice"
    )
    scopes: list[str] = Field(description="Some of read, submit, lab, agent, admin")
    labs: list[str] | None = Field(None, description="Restrict it to these labs' stations")
    projects: list[str] | None = Field(None, description="Restrict it to these projects' runs")
    expires_in_days: int | None = Field(
        None, ge=1, le=MAX_DAYS, description="Left out: it never expires"
    )


class TokenOut(BaseModel):
    id: str
    name: str
    scopes: list[str]
    labs: list[str] | None
    projects: list[str] | None
    created_at: str
    created_by: CreatedBy | None = Field(description="null: made before this was kept")
    owner: CreatedBy | None = Field(
        description="A personal token's person: it may do what they may, within its limits"
    )
    expires_at: str | None = Field(description="null: never")
    last_used_at: str | None = Field(description="To the minute")
    expired: bool


class TokenCreated(TokenOut):
    secret: str = Field(description="Shown once: only its hash is kept")


class TokenBrief(BaseModel):
    id: str
    name: str
    last_used_at: str | None
    expires_at: str | None


class TokenRevoked(BaseModel):
    ok: bool = True
    dry_run: bool = Field(False, description="Nothing was revoked: this is what would be")
    also: list[TokenBrief] = Field(description="The tokens it had made, revoked with it")
    also_revoked: list[str] = Field(description="Ids of the tokens it had made, revoked with it")


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    r = APIRouter()
    store = TokenRegistry(daemon.home.tokens)
    manage = Depends(need("tokens.manage"))

    def error(status: int, code: str, text: str, **more: Any) -> JSONResponse:
        return JSONResponse({"error": text, "code": code, **more}, status_code=status)

    @r.get("/tokens", response_model=list[TokenOut])
    def tokens(_: Principal = manage) -> Any:
        """Every API token, people's personal ones (``owner``) and expired ones too until they're
        revoked. Never their secrets."""
        return [t.view() for t in store.list()]

    @r.post("/tokens", status_code=201, response_model=TokenCreated)
    def create(body: TokenCreate, who: Principal = manage) -> Any:
        """Make a token. The answer has its secret, shown once. A token made by another token
        can't do more than that one or expire later (403 `beyond_yours`), and revoking the first
        revokes it too."""
        days = body.expires_in_days

        def record(t: TokenEntry) -> None:
            if who.kind == "person":  # suspended, say, since this request came in
                policy.check(daemon.sessions.again(who, daemon.sessions.access()), "tokens.manage")
            audit_created(t, who)

        try:
            entry, secret = store.create(
                body.name,
                body.scopes,
                labs=body.labs,
                projects=body.projects,
                expires_in=timedelta(days=days) if days is not None else None,
                by=who,
                record=record,
            )
        except ValueError as e:
            return error(400, "bad_token", str(e))
        except policy.Forbidden as e:
            policy.audit_refused("token.created", who, None, None, str(e), name=body.name)
            return error(403, "beyond_yours", str(e))
        except AuditUnavailable as e:
            return error(503, "audit_unavailable", f"no token was made: {e}")
        return JSONResponse(
            {**entry.view(), "secret": secret},
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    @r.delete("/tokens/{token_id}", response_model=TokenRevoked)
    def revoke(
        token_id: str,
        dry_run: bool = Query(False, description="Say what it would revoke, and change nothing"),
        who: Principal = manage,
    ) -> Any:
        """Revoke a token by its id, and every token it made. Requests using them fail at once.
        If the audit log can't be written, they're still revoked, and the answer is a 503 that
        says it isn't recorded."""
        if dry_run:
            gone = store.would_revoke(token_id, by_name=False)
        else:
            gone = store.revoke(token_id, by_name=False)
        if not gone:
            return error(404, "no_token", f"no token {token_id}: it may be revoked already")
        made = [t for t in gone if t.id != token_id]
        also = {"also_revoked": [t.id for t in made], "also": [t.brief() for t in made]}
        if dry_run:
            return {"ok": True, "dry_run": True, **also}
        why = audit_revoked(gone, who)
        if why is not None:
            log.warning("revoked token %s, but it isn't in the audit log: %s", token_id, why)
            return error(
                503,
                "audit_unavailable",
                f"the token is revoked, but that isn't in the audit log: {why}",
                **also,
            )
        return {"ok": True, **also}

    return r
