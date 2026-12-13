"""Runs handed over by an existing CI job: jigworks submit (decision 0016, section 7). Stream E.

``POST /submit`` starts a run of one of the coordinator's repos, as ``POST /runs`` does over
TCP, but the coordinator alone chooses the event, the trigger and (as always) the trust: the
body has none of them. ``jigworks submit`` then follows the run's events.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, get_args

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from jigworks import audit
from jigworks.api import webhooks
from jigworks.api.app import FiltersIn
from jigworks.auth import policy
from jigworks.auth.principal import Principal

log = logging.getLogger(__name__)

# A commit is hex; a ref is what git names one. Neither may look like an option to git.
COMMIT = r"^[0-9a-fA-F]{7,64}$"
REF = r"^[A-Za-z0-9_][A-Za-z0-9_./+@-]{0,254}$"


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


class SubmitOut(BaseModel):
    run_id: str
    event: str
    trigger: str


def submit_event() -> tuple[str, str]:
    """The event and trigger a submitted run gets: ``submit`` once the plan and the run record
    know it (decision 0016, section 7), else today's ``manual`` event and ``api`` trigger."""
    from jigworks.plan.models import BUILTIN_EVENTS
    from jigworks.records.models import RunRecord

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
        """Start a run for a CI job (``jigworks submit``): one of the coordinator's repos at a
        ref or commit. The coordinator sets the event, trigger and trust."""
        repo = next(
            (
                c
                for c in daemon.config.repos
                if webhooks.norm_url(c.url) == webhooks.norm_url(body.repo)
            ),
            None,
        )
        if repo is None:
            raise HTTPException(403, "repo must be one of the coordinator's repos")
        project = daemon.config.project_of(repo.url)
        if not policy.may_project(principal, project):
            raise HTTPException(
                403, f"{principal.kind} {principal.name!r} may not act on project {project!r}"
            )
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
        }
        run_id = daemon.submit({k: v for k, v in data.items() if v is not None})
        try:
            audit.emit(
                "run.submitted",
                actor=principal,
                subject=audit.Subject("run", run_id),
                project=project,
                repo=repo.url,
                ref=body.ref,
                commit=body.commit,
                event=event,
                via="submit",
            )
        except Exception as e:  # best effort: the run is queued either way
            log.warning("audit run.submitted %s: %s", run_id, e)
        return SubmitOut(run_id=run_id, event=event, trigger=trigger)

    return r
