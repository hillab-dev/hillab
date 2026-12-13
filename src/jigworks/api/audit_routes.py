"""The audit log over HTTP: GET /audit (decision 0016, section 6.3). Stream A."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    return APIRouter()
