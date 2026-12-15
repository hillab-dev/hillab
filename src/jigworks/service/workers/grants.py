"""Attempt tokens (decision 0015, section 3): test code reaches its stations through the daemon.

When a lab test starts, the daemon grants its attempt a random token bound to the attempt's
stations and an expiry. The attempt's process gets the token, never an agent's key; the daemon's
station proxy (``api/proxy.py``) forwards its calls to the agents and refuses any other station.
When the attempt ends the grant is revoked, before station teardown: test code that outlives its
attempt can no longer reach a board.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from jigworks.util.timefmt import iso

# What one attempt may upload to its stations' agents (images to flash, oeqa exports).
UPLOAD_CAP_BYTES = 8 * 1024**3


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class AttemptGrant:
    """What one attempt's code may call through the station proxy (decision 0015): its
    stations, by a token of its own, while it runs."""

    attempt: str
    token_hash: str
    stations: dict[str, Any]  # station id -> Station (with its real agent)
    expires: float  # monotonic
    # the agent leases opened through the proxy: lease id -> (station id, the agent's lease token)
    leases: dict[str, tuple[str, str]] = field(default_factory=dict)
    uploaded: int = 0
    revoked: bool = False
    log: list[str] = field(default_factory=list)  # refusals, for the attempt's attachments
    on_revoke: list[Callable[[], None]] = field(default_factory=list)  # open console streams
    # error codes the agents returned to this attempt's calls: a sandboxed record's station
    # diagnoses count only if the proxy saw them (decision 0015, section 4)
    seen_errors: set[str] = field(default_factory=set)

    def saw(self, code: str) -> None:
        self.seen_errors.add(code)

    def note(self, line: str) -> None:
        self.log.append(f"{iso()} {line}")


class GrantError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


class Grants:
    """The daemon's live attempt grants (in memory: a restart ends every attempt anyway)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._grants: dict[str, AttemptGrant] = {}

    def grant(self, attempt: str, stations: dict[str, Any], ttl_s: float) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._grants[attempt] = AttemptGrant(
                attempt, _hash(token), dict(stations), time.monotonic() + ttl_s
            )
        return token

    def revoke(self, attempt: str) -> AttemptGrant | None:
        with self._lock:
            g = self._grants.pop(attempt, None)
        if g is not None:
            g.revoked = True
            for close in list(g.on_revoke):
                with contextlib.suppress(Exception):
                    close()
        return g

    def check(self, attempt: str, token: str | None, station: str | None = None) -> AttemptGrant:
        """The attempt's grant, if ``token`` is its token and it may use ``station``."""
        with self._lock:
            g = self._grants.get(attempt)
        if g is None:
            raise GrantError(410, "attempt_ended", f"attempt {attempt} has ended (or never began)")
        if not token or not hmac.compare_digest(_hash(token), g.token_hash):
            raise GrantError(401, "bad_token", "a valid attempt token is required")
        if time.monotonic() > g.expires:
            self.revoke(attempt)
            raise GrantError(410, "attempt_ended", f"attempt {attempt}'s token expired")
        if station is not None and station not in g.stations:
            g.note(f"refused: station {station} is not leased to this attempt")
            raise GrantError(
                403, "not_leased", f"station {station} is not leased to attempt {attempt}"
            )
        return g

    def active(self) -> list[str]:
        with self._lock:
            return sorted(self._grants)
