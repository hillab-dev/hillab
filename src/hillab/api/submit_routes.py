"""Runs handed over by an existing CI job: hillab submit (decision 0016, section 7). Stream E.

``POST /submit`` starts a run of one of the coordinator's repos, as ``POST /runs`` does over
TCP, but the coordinator alone chooses the event, the trigger and (as always) the trust: the
body has none of them. ``hillab submit`` then follows the run's events.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, get_args

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from hillab import policy
from hillab.api.models import COMMIT, REF, FiltersIn
from hillab.principal import Principal
from hillab.util.ci import MAX_LENGTH, check_ci_url
from hillab.util.urls import norm_url

log = logging.getLogger(__name__)


class SubmitIn(BaseModel):
    """What a CI job hands over. No event, trigger, trust or requester: the coordinator sets
    them (an unknown field, ``trust`` included, is refused with 422)."""

    model_config = ConfigDict(extra="forbid")
    repo: str = Field(description="Repo URL: one of the coordinator's repos")
    ref: str | None = Field(None, pattern=REF, description="Branch or tag, e.g. refs/heads/main")
    commit: str | None = Field(None, pattern=COMMIT, description="Commit SHA; else the ref's head")
    plan: str | None = Field(
        None,
        description="The plan's path in the repo; must be the one the coordinator's config names",
    )
    filters: FiltersIn = Field(default_factory=FiltersIn)
    ci_url: str | None = Field(
        None,
        max_length=MAX_LENGTH,
        description="The CI job that submits the run, an http(s) URL; the run links back to it",
    )

    @field_validator("ci_url")
    @classmethod
    def _ci_url(cls, v: str | None) -> str | None:
        return None if v is None else check_ci_url(v)


class SubmitOut(BaseModel):
    run_id: str
    event: str
    trigger: str


def submit_event() -> tuple[str, str]:
    """The event and trigger a submitted run gets: ``submit`` once the plan and the run record
    know it (decision 0016, section 7), else today's ``manual`` event and ``api`` trigger."""
    from hillab.plan.models import BUILTIN_EVENTS
    from hillab.records.models import RunRecord

    event = "submit" if "submit" in BUILTIN_EVENTS else "manual"
    triggers = get_args(RunRecord.model_fields["trigger"].annotation)
    return event, "submit" if "submit" in triggers else "api"


def _same_path(a: str, b: str) -> bool:
    def norm(p: str) -> str:
        parts = [x for x in p.replace("\\", "/").split("/") if x not in ("", ".")]
        return "/".join(parts)

    return norm(a) == norm(b)


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    r = APIRouter()
    submit_scope = Depends(need("submit"))

    @r.post("/submit", status_code=201, response_model=SubmitOut)
    def submit(body: SubmitIn, principal: Principal = submit_scope) -> SubmitOut:
        """Start a run for a CI job (``hil submit``): one of the coordinator's repos at a
        ref or commit. The coordinator sets the event, trigger and trust."""
        repo = next(
            (c for c in daemon.config.repos if norm_url(c.url) == norm_url(body.repo)),
            None,
        )
        if repo is None:
            raise HTTPException(403, "repo must be one of the coordinator's repos")
        project = daemon.config.project_of(repo.url)
        # a developer of the project (a viewer may not); a token: its projects (decision 0014)
        policy.check(principal, "submit", project=project, config=daemon.config)
        if body.plan is not None and not _same_path(body.plan, repo.plan):
            raise HTTPException(
                422,
                f"this coordinator runs the plan its config names for the repo "
                f"({repo.plan!r}), not {body.plan!r}",
            )
        event, trigger = submit_event()
        data: dict[str, Any] = {
            "repo": repo.url,
            "ref": body.ref,
            "commit": body.commit,
            "event": event,
            "trigger": trigger,
            "filters": body.filters.model_dump(),
            "priority": "interactive",
            "requested_by": principal.name,
            "ci_url": body.ci_url,
        }
        # the daemon records run.submitted with the caller (one event per run)
        run_id = daemon.submit(
            {k: v for k, v in data.items() if v is not None}, principal=principal
        )
        return SubmitOut(run_id=run_id, event=event, trigger=trigger)

    return r
