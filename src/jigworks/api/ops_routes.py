"""Health over HTTP: GET /healthz and GET /readyz, public, codes only (decision 0017,
section 3.6). Stream O."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    return APIRouter()
