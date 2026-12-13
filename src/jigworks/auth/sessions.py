"""Sessions for people who logged in (decision 0016, section 3.3). Stream B."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jigworks.auth.principal import Principal

SESSION_PREFIX = "jwsess_"
COOKIE = "__Host-jw_session"


class SessionStore:
    """Sessions in the daemon's database: only each secret's SHA-256 is kept."""

    def __init__(self, daemon: Any):
        self.daemon = daemon

    def resolve(self, request: Any, bearer: str | None) -> Principal | None:
        """The person behind a ``jwsess_`` bearer or the session cookie; None if there's none
        or it's expired, revoked or no longer allowed."""
        return None

    def check_csrf(self, request: Any, principal: Principal) -> str | None:
        """Why a cookie-authenticated write is refused (None: allowed)."""
        return None
