"""Results from a team's own CI: ``hillab import junit`` (``records/importer.py``).

``POST /imports/junit`` adds one CI job's JUnit results to an imported run: a new one, the one
its ``run_key`` names (several jobs of one workflow share it), or ``run_id``. With ``close``
the run's gate is judged; a body with only ``run_key`` and ``close`` closes the run its jobs
filled. It takes the ``submit`` scope: the same CI token that may start a run on the
coordinator may record one it ran itself, for the same projects.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from hillab import policy
from hillab.principal import Principal
from hillab.records.importer import ImportRefused, ImportRequest


class ImportedJobOut(BaseModel):
    job_id: str
    key: str
    status: str
    flaky: bool
    muted: str | None = None  # the known issue that muted its failure


class ImportOut(BaseModel):
    run_id: str
    created: bool
    closed: bool
    outcome: str
    jobs: list[ImportedJobOut]
    gates: list[dict[str, Any]]


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The route; ``need(action)`` is the dependency it declares its action with."""
    r = APIRouter()
    submit_scope = Depends(need("submit"))

    @r.post("/imports/junit", status_code=201, response_model=ImportOut)
    def import_junit(body: ImportRequest, principal: Principal = submit_scope) -> ImportOut:
        """Add a CI job's JUnit results to an imported run (``hil import junit``), and close
        the run when asked. Each suite becomes a job, each test case a case. Imported runs
        have no station and no lab diagnosis."""
        if tcp and not body.repo:
            raise HTTPException(422, "give the repo the results are of")
        # as for a submitted run: a developer of the project, a token with its projects
        policy.check(
            principal, "submit", project=daemon.config.project_of(body.repo), config=daemon.config
        )
        try:
            res = daemon.import_results(body, principal=principal)
        except ImportRefused as e:
            raise HTTPException(e.status, str(e)) from None
        return ImportOut(**res.json())

    return r
