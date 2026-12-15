"""The store over HTTP: GET /store (decision 0017, section 2.11)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel


class StoreStatus(BaseModel):
    backend: str  # sqlite | postgresql
    schema_version: int | None
    store_id: str | None  # the index's
    results_store_id: str  # results/.store-id
    counts: dict[str, int]
    mirror: dict[str, Any]  # configured; url, running, runs_pending, last_success, last_error


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    r = APIRouter()
    store_read = Depends(need("store.read"))

    @r.get("/store", response_model=StoreStatus, dependencies=[store_read])
    def store() -> dict[str, Any]:
        """The index's backend, schema version and store id, its counts, and the mirror's
        state (runs pending, last success, last error)."""
        from jigworks.service.store import status

        if getattr(daemon, "index", None) is None:
            raise HTTPException(503, "the daemon's index isn't open")
        return status(
            daemon.home, daemon.index, daemon.config, getattr(daemon, "store_mirror", None)
        )

    return r
