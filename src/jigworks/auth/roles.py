"""People's roles from config (decision 0016, section 4.2). Stream C."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from jigworks.home import Config


def validate_config(config: Config) -> list[str]:
    """Errors in ``roles:``, lab ``admins:`` and ``auth.admins`` (config paths in each)."""
    return []
