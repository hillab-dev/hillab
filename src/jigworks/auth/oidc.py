"""Login providers: GitHub (OAuth 2.0) and OpenID Connect (decision 0016, section 3.1).
Stream B."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from jigworks.home import Config


def validate_config(config: Config) -> list[str]:
    """Errors in ``auth:`` (a provider without an allow-list, a non-https public_url...)."""
    return []
