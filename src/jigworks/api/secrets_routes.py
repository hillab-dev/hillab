"""Secrets' names and bindings; set and remove (decision 0016, section 5.4).

No route returns a value. Secrets defined in ``config.yaml`` are read-only here (409).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from jigworks.principal import Principal
from jigworks.service.auth import policy

Event = Literal["push", "tag", "pr", "schedule", "manual", "submit"]


class SecretIn(BaseModel):
    """A value and who may have it. The value is stored, never returned."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    value: str = Field(min_length=1, max_length=1 << 20)
    refs: list[str] = Field(min_length=1, description="Branches or tags (globs): refs/heads/main")
    events: list[Event] = Field(default_factory=lambda: ["push", "tag", "schedule"])
    jobs: Literal["tests", "builds", "both"] = "tests"
    workers: list[str] = Field(default_factory=list, description="Empty: any that takes secrets")
    as_: Literal["env", "file"] = Field("env", alias="as")


class SecretOut(BaseModel):
    name: str
    project: str | None
    projects: list[str] | Literal["*"]
    source: Literal["config", "store"]
    refs: list[str]
    events: list[str]
    jobs: str
    workers: list[str]
    as_: str = Field(alias="as")
    from_: str = Field(alias="from", description="env:NAME for a config secret; else file")


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    api = APIRouter()
    read = Depends(need("secrets.read"))
    manage = Depends(need("secrets.manage"))  # a refusal: secret.set, or on DELETE removed

    def check(p: Principal, project: str, name: str, kind: str) -> None:
        # the action, not just the project: a viewer of a project may not manage its secrets
        if not policy.may(p, "secrets.manage", project=project, config=daemon.config):
            why = f"{p.kind} {p.name!r} may not act on project {project!r}"
            from jigworks.service import audit

            # the refusal stands whether or not it can be recorded
            policy.audit_refused(
                kind, p, audit.Subject("secret", f"{project}/{name}"), project, why
            )
            raise HTTPException(403, why)

    def errors(fn: Callable[[], Any]) -> Any:
        from jigworks.service.secrets.manage import ConfigDefined, NotFound
        from jigworks.service.secrets.store import StoreError

        try:
            return fn()
        except ConfigDefined as e:
            raise HTTPException(409, str(e)) from None
        except NotFound as e:
            raise HTTPException(404, str(e)) from None
        except (StoreError, ValueError) as e:
            raise HTTPException(422, str(e)) from None

    @api.get("/secrets", response_model=list[SecretOut], response_model_by_alias=True)
    def secrets(project: str | None = Query(None), token: Principal = read) -> list[dict[str, Any]]:
        """Secrets' names and bindings (never a value): those of the projects the caller acts
        for."""
        from jigworks.service.secrets.manage import list_secrets

        rows = list_secrets(daemon.config, daemon.home, project)
        if token.kind != "person" and not policy.restricted(token):
            return rows
        return [
            r
            for r in rows
            if r["project"] is not None
            and policy.may(token, "secrets.read", project=r["project"], config=daemon.config)
        ]

    @api.put("/secrets/{project}/{name}", response_model=SecretOut, response_model_by_alias=True)
    def secret_set(
        project: str, name: str, body: SecretIn, token: Principal = manage
    ) -> dict[str, Any]:
        """Set a stored secret's value and binding (audited). Config secrets: 409."""
        from jigworks.service.secrets.manage import set_secret

        check(token, project, name, "secret.set")
        binding = body.model_dump(by_alias=True, exclude={"value"})
        return errors(
            lambda: set_secret(
                daemon.config, daemon.home, project, name, body.value, binding, token, via="api"
            )
        )

    @api.delete("/secrets/{project}/{name}")
    def secret_remove(project: str, name: str, token: Principal = manage) -> dict[str, Any]:
        """Remove a stored secret (audited). Config secrets: 409."""
        from jigworks.service.secrets.manage import remove_secret

        check(token, project, name, "secret.removed")
        errors(lambda: remove_secret(daemon.config, daemon.home, project, name, token, via="api"))
        return {"ok": True}

    return api
