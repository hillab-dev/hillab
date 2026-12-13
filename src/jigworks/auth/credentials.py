"""The CLI's sessions, per coordinator URL, in ``~/.config/jigworks/credentials.json`` (0600).
Stream B."""

from __future__ import annotations

from typing import Any


def load(url: str) -> str | None:
    """The session secret for this coordinator, if logged in and not expired."""
    return None


def save(url: str, entry: dict[str, Any]) -> None:
    raise NotImplementedError


def delete(url: str) -> None:
    raise NotImplementedError
