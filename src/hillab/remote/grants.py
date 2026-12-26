"""Grants: who may drive a station through the daemon's station proxy (``remote/proxy.py``).

Two kinds, one check (decision 0022, section 2):

* **attempt** (decision 0015, section 3): when a lab test starts, the ``workers`` plug-in grants
  its attempt a random token bound to the attempt's stations and an expiry. The attempt's
  process gets the token, never an agent's key. When the attempt ends the grant is revoked,
  before station teardown: test code that outlives its attempt can no longer reach a board.
* **lease**: an interactive lease's holder (``hillab lab lease``, from any machine) gets one
  for the leased station, until the lease ends.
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

from hillab.util.timefmt import iso

# What one attempt may upload to its stations' agents (images to flash, oeqa exports).
UPLOAD_GB = 8.0  # unless `limits.upload_gb` says


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class Grant:
    """What one attempt's code, or one lease's holder, may call through the station proxy: its
    stations, by a token of its own, while it lasts."""

    id: str  # the attempt's, or the interactive lease's
    token_hash: str
    stations: dict[str, Any]  # station id -> Station (with its real agent)
    expires: float  # monotonic
    kind: str = "attempt"
    # the agent leases opened through the proxy: lease id -> (station id, the agent's lease token)
    leases: dict[str, tuple[str, str]] = field(default_factory=dict)
    uploaded: int = 0
    upload_cap: int = int(UPLOAD_GB * 1024**3)  # bytes in all
    revoked: bool = False
    log: list[str] = field(default_factory=list)  # refusals, for the attempt's attachments
    on_revoke: list[Callable[[], None]] = field(default_factory=list)  # open console streams
    # error codes the agents returned to this attempt's calls: a sandboxed record's station
    # diagnoses count only if the proxy saw them (decision 0015, section 4)
    seen_errors: set[str] = field(default_factory=set)
    # a lease's: whether it flashed (or forwarded), so the canary runs when it ends; when it
    # was last used and its open streams, for the idle timeout (decision 0022, section 2)
    changed: bool = False
    last_used: float = field(default_factory=time.monotonic)
    streams: int = 0
    via_proxy: bool = False  # its holder promised to use only the proxy (a laptop)
    actor: Any = None  # a lease's holder, for the audit log
    # a lease's agent leases, kept open between its holder's commands: agent lease id -> what
    # the agent answered when it opened (its token aside), replayed to the next opener
    kept: dict[str, dict[str, Any]] = field(default_factory=dict)

    def touch(self) -> None:
        """An operation through the proxy: the lease isn't idle."""
        self.last_used = time.monotonic()

    def idle_s(self) -> float:
        """Seconds with no operation and no open stream (0 while a stream is open or an
        operation, an upload, is in flight)."""
        return 0.0 if self.streams else time.monotonic() - self.last_used

    def saw(self, code: str) -> None:
        self.seen_errors.add(code)

    def note(self, line: str) -> None:
        self.log.append(f"{iso()} {line}")


AttemptGrant = Grant  # the name decision 0015 gave it


class GrantError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


class Grants:
    """The daemon's live grants of one kind (in memory: a restart ends every attempt and
    lease anyway)."""

    def __init__(self, kind: str = "attempt", upload_gb: float = UPLOAD_GB) -> None:
        self.kind = kind
        self.upload_cap = int(upload_gb * 1024**3)
        self._lock = threading.Lock()
        self._grants: dict[str, Grant] = {}

    def grant(self, attempt: str, stations: dict[str, Any], ttl_s: float) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._grants[attempt] = Grant(
                attempt,
                _hash(token),
                dict(stations),
                time.monotonic() + ttl_s,
                self.kind,
                upload_cap=self.upload_cap,
            )
        return token

    def get(self, key: str) -> Grant | None:
        with self._lock:
            return self._grants.get(key)

    def all(self) -> list[Grant]:
        with self._lock:
            return list(self._grants.values())

    def revoke(self, attempt: str) -> Grant | None:
        with self._lock:
            g = self._grants.pop(attempt, None)
        if g is not None:
            g.revoked = True
            for close in list(g.on_revoke):
                with contextlib.suppress(Exception):
                    close()
        return g

    def check(self, attempt: str, token: str | None, station: str | None = None) -> Grant:
        """The grant, if ``token`` is its token and it may use ``station``."""
        k = self.kind
        with self._lock:
            g = self._grants.get(attempt)
        if g is None:
            raise GrantError(410, f"{k}_ended", f"{k} {attempt} has ended (or never began)")
        if not token or not hmac.compare_digest(_hash(token), g.token_hash):
            raise GrantError(401, "bad_token", f"a valid {k} token is required")
        if time.monotonic() > g.expires:
            self.revoke(attempt)
            raise GrantError(410, f"{k}_ended", f"{k} {attempt}'s token expired")
        if station is not None and station not in g.stations:
            g.note(f"refused: station {station} is not leased to this {k}")
            raise GrantError(403, "not_leased", f"station {station} is not leased to {k} {attempt}")
        return g

    def active(self) -> list[str]:
        with self._lock:
            return sorted(self._grants)
