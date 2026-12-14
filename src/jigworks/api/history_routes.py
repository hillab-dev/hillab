"""The per-test history and the station timeline over HTTP: GET /tests,
GET /tests/{test_id}/history, GET /timeline (decision 0017, section 4). Stream H."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    return APIRouter()
