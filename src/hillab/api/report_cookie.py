"""A short-lived cookie that opens the static report at ``/report`` for an API token.

A browser that logged in sends its session cookie with a plain link to ``/report``; a token
pasted into the dashboard lives in the page and can't ride on a link. So the dashboard trades
it, with ``POST /report/session`` and the token in the ``Authorization`` header, for this
cookie: ``Path=/report``, ``HttpOnly``, ``SameSite=Strict``, ``Secure`` over https, good for
15 minutes.

The cookie's value is opaque, ``hlrep_`` and 32 random bytes. The daemon keeps only its
SHA-256, in memory, with the token's id and when it expires (a restart ends every one). Each
request it opens is checked again: not expired, the token still in ``tokens.json`` (a revoked
one is gone) and not expired itself, and the token still allowed the whole report. It opens the report's pages and
nothing else: no other route reads it, and ``/report.tar.gz`` stays bearer-only.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from typing import Any

from hillab import policy
from hillab.api.tokens import TokenRegistry
from hillab.principal import Principal, from_token

COOKIE = "hl_report"
PREFIX = "hlrep_"
TTL_S = 900  # 15 minutes
MAX_LIVE = 1000  # cookies at once; past it, the oldest goes


def now() -> float:
    """The clock (tests move it)."""
    return time.time()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def secure(request: Any, config: Any) -> bool:
    """Whether to mark the cookie ``Secure``: the request came over https (uvicorn reads a
    local proxy's ``X-Forwarded-Proto``), or browsers reach the coordinator at an https
    ``auth.public_url``."""
    if request.url.scheme == "https":
        return True
    auth = getattr(config, "auth", None)
    return bool(auth is not None and str(auth.public_url).startswith("https://"))


def path(request: Any) -> str:
    """The cookie's path: ``/report`` under the app's root path, if it's served under one."""
    return str(request.scope.get("root_path") or "").rstrip("/") + "/report"


class ReportCookies:
    """The live report cookies of one listener: SHA-256 of the value -> (token id, expiry)."""

    def __init__(self, tokens: TokenRegistry):
        self.tokens = tokens
        self._lock = threading.Lock()
        self._live: dict[str, tuple[str, float]] = {}

    def issue(self, principal: Principal) -> tuple[str, float]:
        """A new cookie value for this token, and when it expires. Only a token that may read
        everything gets one (the caller has checked; this checks again)."""
        entry = principal.token
        if principal.kind != "token" or entry is None or not policy.reads_everything(principal):
            raise ValueError("only a token that may read every project gets a report cookie")
        value = PREFIX + secrets.token_urlsafe(32)
        t = now()
        with self._lock:
            for k, (_, exp) in list(self._live.items()):
                if exp <= t:
                    del self._live[k]
            while len(self._live) >= MAX_LIVE:
                del self._live[min(self._live, key=lambda k: self._live[k][1])]
            self._live[_digest(value)] = (entry.id, t + TTL_S)
        return value, t + TTL_S

    def resolve(self, value: str | None) -> Principal | None:
        """The token behind a cookie, if the cookie is live and the token still exists and may
        read everything; None otherwise (and an expired or orphaned cookie is forgotten)."""
        if not value or not value.startswith(PREFIX):
            return None
        key = _digest(value)
        with self._lock:
            found = self._live.get(key)
            if found is None:
                return None
            token_id, exp = found
            if exp <= now():
                del self._live[key]
                return None
        entry = next((e for e in self.tokens.list() if e.id == token_id), None)
        p = from_token(entry) if entry is not None and not entry.expired() else None
        if p is None or not policy.reads_everything(p):
            with self._lock:
                self._live.pop(key, None)
            return None
        return p
