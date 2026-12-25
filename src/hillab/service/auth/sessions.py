"""Sessions for people who logged in (decision 0016, section 3.3).

A session is opaque: ``hlsess_`` + 32 random bytes, shown once (in a cookie or to the CLI).
The ``session`` table in the daemon's database keeps only its SHA-256, with who logged in and
when. Pending web logins and device codes live in memory: a restart only means logging in
again. Every request checks expiry, idle time, revocation, suspension and the provider's
allow-list (the config or the access file may have changed since the login).
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    Column,
    Float,
    MetaData,
    String,
    Table,
    Text,
    and_,
    delete,
    insert,
    or_,
    select,
    update,
)

from hillab.util.ids import new_id
from hillab.util.timefmt import parse_duration

if TYPE_CHECKING:
    from hillab.home import AuthConfig, Config, ProviderConfig
    from hillab.principal import Principal
    from hillab.service.auth.access import AccessData
    from hillab.service.auth.oidc import Identity
    from hillab.service.auth.roles import Pins

from hillab.principal import SESSION_PREFIX

log = logging.getLogger("hillab.service.auth")

COOKIE = "__Host-hl_session"
LOGIN_COOKIE = "__Host-hl_login"  # binds a pending web login to the browser that started it
CSRF_HEADER = "X-Hillab-CSRF"
LOGIN_TTL_S = 600.0  # a pending login's state is good for 10 minutes, once
DEVICE_TTL_S = 600.0
DEVICE_INTERVAL_S = 5
SEEN_EVERY_S = 60.0  # last_seen_at is written at most once a minute
SWEEP_EVERY_S = 3600.0
MAX_PENDING = 10_000  # pending logins or device codes at once; past it, the oldest goes
USER_CODE_ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"  # no vowels, no look-alikes (RFC 8628 6.1)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SUSPENDED = "Your access to this coordinator is suspended."


def now() -> float:
    """The clock (tests freeze it)."""
    return time.time()


def sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_secret() -> str:
    return SESSION_PREFIX + secrets.token_urlsafe(32)


session_meta = MetaData()

session_t = Table(
    "session",
    session_meta,
    Column("id", String, primary_key=True),
    Column("sha256", String, unique=True, index=True),
    Column("kind", String),  # web | cli
    Column("provider", String),
    Column("subject", String, index=True),
    Column("login", String),
    Column("name", String),
    Column("email", String),
    Column("email_verified", Boolean),
    Column("groups", Text),  # JSON [[name, id], ...]
    Column("groups_missing", Text),  # why the groups are unknown or not all there, or NULL
    Column("hosted_domain", String),  # Google Workspace's, for the allow-list
    Column("created_at", Float),
    Column("authenticated_at", Float),  # when the person logged in at the provider
    Column("expires_at", Float, index=True),
    Column("last_seen_at", Float),
    Column("client_addr", String),
    Column("client_agent", String),
    Column("csrf", String),
    Column("revoked_at", Float),
)


@dataclass
class PendingLogin:
    """A web login between ``/auth/login`` and its callback."""

    provider: str
    verifier: str  # PKCE
    nonce: str
    next: str
    binding: str  # sha256 of the login cookie's value
    created: float
    invite: str | None = None  # sha256 of the invitation being accepted (invites.py)


@dataclass
class DeviceCode:
    """A CLI's login (RFC 8628's shape) waiting for a person to approve it in a browser."""

    user_code: str
    created: float
    client_addr: str
    client_agent: str
    interval: int = DEVICE_INTERVAL_S
    last_poll: float = 0.0
    status: str = "pending"  # pending | approved | denied
    approved_by: dict[str, Any] | None = None  # the approving web session's row
    extra: dict[str, Any] = field(default_factory=dict)


def iso_at(t: float | None) -> str | None:
    if t is None:
        return None
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _client(request: Any) -> tuple[str, str]:
    addr = getattr(getattr(request, "client", None), "host", None) or ""
    agent = (request.headers.get("user-agent") or "")[:200]
    return addr, agent


def require_fresh(principal: Principal, action: str, config: Config) -> None:
    """401 "log in again" if ``action`` needs a recent login and this person's is older than
    ``auth.fresh`` (decision 0016, section 3.3). Tokens and the Unix socket are exempt."""
    from fastapi import HTTPException

    from hillab.policy import FRESH

    if principal.kind != "person" or action not in FRESH or config.auth is None:
        return
    at = principal.authenticated_at
    limit = parse_duration(config.auth.fresh)
    if at is None or now() - at.timestamp() > limit:
        raise HTTPException(
            401, f"log in again: {action} needs a login in the last {config.auth.fresh}"
        )


class SessionTable:
    """Sessions in the daemon's database: only each secret's SHA-256 is kept."""

    def __init__(self, daemon: Any):
        self.daemon = daemon
        self._lock = threading.Lock()
        self._swept = 0.0
        self.logins: dict[str, PendingLogin] = {}  # state -> pending login
        self.devices: dict[str, DeviceCode] = {}  # sha256(device_code) -> device code
        self._access: Any = None  # the access file, for reading: it keeps what it last read
        self._access_error = ""  # logged once, not on every request

    # -------------------------------------------------------------- the access file
    def access(self) -> AccessData:
        """The access file as it is now (decision 0043). One that can't be read is a 503: who is
        suspended, and who has which role, are never guessed."""
        from hillab.service.auth.access import AccessData, AccessFile, why_unreadable

        home = getattr(self.daemon, "home", None)
        if home is None:
            return AccessData()
        if self._access is None:
            self._access = AccessFile.at(home)
        try:
            data = self._access.read()
        except (OSError, ValueError) as e:
            from fastapi import HTTPException

            if str(e) != self._access_error:
                self._access_error = str(e)
                log.error(
                    "%s can't be read, so people are refused: %s",
                    self._access.path,
                    why_unreadable(e),
                )
            raise HTTPException(
                503,
                "the coordinator can't read who has access, so it refuses everyone who logs in "
                "until an admin fixes it (its log says what's wrong)",
            ) from None
        self._access_error = ""
        return data

    def login_refusal(self, ident: Identity, cfg: ProviderConfig) -> tuple[str, str] | None:
        """Why someone the provider vouched for may not log in (None: they may): the audit
        log's reason, and what to tell them. ``create`` checks the suspension again."""
        from hillab.service.auth.oidc import identity_allowed

        access, who = self.access(), f"{ident.provider}:id/{ident.subject}"
        if access.suspension(who) is not None:
            return "suspended", f"{SUSPENDED} Ask one of its admins to restore it."
        if access.is_admitted(who) or identity_allowed(
            ident, cfg, getattr(self.daemon, "home", None)
        ):
            return None
        return "not_allowed", f"{ident.login} may not log in here through {cfg.name}."

    def no_longer_a_guest(self, ident: Identity, cfg: ProviderConfig) -> None:
        """Someone a maintainer let in whom the allow-list now lets in itself (they joined the
        org) is like anyone else on it: their admission goes, so leaving ends their access."""
        from hillab.service.auth.access import AccessFile
        from hillab.service.auth.oidc import identity_allowed

        who = f"{ident.provider}:id/{ident.subject}"
        if self.access().guest_in(who) is None or not identity_allowed(
            ident, cfg, self.daemon.home
        ):
            return
        try:
            with AccessFile.at(self.daemon.home).change(config_admins=True) as data:
                data.admitted[:] = [a for a in data.admitted if a.person_id != who]
        except (OSError, ValueError) as e:  # they stay a guest, which gives them less
            log.warning("can't end a guest's admission: %s", type(e).__name__)

    # -------------------------------------------------------------- storage
    @property
    def auth(self) -> AuthConfig:
        auth = self.daemon.config.auth
        assert auth is not None
        return auth

    def _engine(self) -> Any:
        index = self.daemon.index
        if index is None:
            raise RuntimeError("the daemon's index isn't open")
        return index.engine  # the session table is made by the index's migrations

    def create(
        self,
        ident: Identity,
        *,
        kind: str,
        client_addr: str,
        client_agent: str,
        authenticated_at: float | None = None,
        expires_by: float | None = None,
        approved_by: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """A new session for ``ident``: its secret (shown once) and its row. ``expires_by``
        caps its expiry (a CLI session never outlives the web session that approved it),
        and ``approved_by`` is that session's id: if it was ended meanwhile, 400.

        A suspended person gets none (403). That's checked here, under the lock
        ``revoke_person`` takes: a login finishing while someone is suspended either sees the
        suspension or has its session ended by it."""
        t = now()
        lifetime = parse_duration(
            self.auth.session.cli_lifetime if kind == "cli" else self.auth.session.lifetime
        )
        expires_at = t + lifetime if expires_by is None else min(t + lifetime, expires_by)
        secret = new_secret()
        row = {
            "id": new_id("session"),
            "sha256": sha256(secret),
            "kind": kind,
            "provider": ident.provider,
            "subject": ident.subject,
            "login": ident.login,
            "name": ident.name,
            "email": ident.email,
            "email_verified": ident.email_verified,
            "groups": json.dumps(sorted([list(g) for g in ident.groups])),
            "groups_missing": ident.groups_missing,
            "hosted_domain": ident.hosted_domain,
            "created_at": t,
            "authenticated_at": authenticated_at if authenticated_at is not None else t,
            "expires_at": expires_at,
            "last_seen_at": t,
            "client_addr": client_addr,
            "client_agent": client_agent[:200],
            "csrf": secrets.token_urlsafe(24),
            "revoked_at": None,
        }
        from fastapi import HTTPException

        from hillab.service.auth import people

        with self._lock, self._engine().begin() as c:
            if self.access().suspension(people.person_id(row)) is not None:
                raise HTTPException(403, SUSPENDED)
            if approved_by is not None:  # "log out everywhere" may have come in between
                live = select(session_t.c.id).where(
                    and_(session_t.c.id == approved_by, session_t.c.revoked_at.is_(None))
                )
                if c.execute(live).first() is None:
                    raise HTTPException(400, "access_denied")
            c.execute(insert(session_t).values(**row))
            people.remember(c, row)
        return secret, row

    def get(self, session_id: str) -> dict[str, Any] | None:
        with self._engine().begin() as c:
            r = c.execute(select(session_t).where(session_t.c.id == session_id)).mappings().first()
        return dict(r) if r else None

    def _by_secret(self, secret: str) -> dict[str, Any] | None:
        with self._engine().begin() as c:
            r = (
                c.execute(select(session_t).where(session_t.c.sha256 == sha256(secret)))
                .mappings()
                .first()
            )
        return dict(r) if r else None

    def list(self, *, provider: str | None = None, subject: str | None = None) -> list[dict]:
        """Live sessions (not expired or revoked), newest first; their secrets aren't kept.
        Only looks: the allow-list check pins no name (``roles.PinsSnapshot``)."""
        from fastapi import HTTPException

        from hillab.service.auth.access import AccessData
        from hillab.service.auth.roles import PinsSnapshot

        pins = PinsSnapshot.at(self.daemon.home)
        try:
            access = self.access()
        except HTTPException:  # nobody's session works now, but an admin's token can end them
            access = AccessData()
        t = now()
        q = select(session_t).where(
            and_(session_t.c.revoked_at.is_(None), session_t.c.expires_at > t)
        )
        if provider is not None:
            q = q.where(session_t.c.provider == provider)
        if subject is not None:
            q = q.where(session_t.c.subject == subject)
        with self._engine().begin() as c:
            rows = [dict(r) for r in c.execute(q).mappings()]
        return sorted(
            (r for r in rows if self.refusal(r, t, pins=pins, access=access) is None),
            key=lambda r: r["created_at"],
            reverse=True,
        )

    def revoke(self, session_id: str) -> bool:
        with self._engine().begin() as c:
            res = c.execute(
                update(session_t)
                .where(and_(session_t.c.id == session_id, session_t.c.revoked_at.is_(None)))
                .values(revoked_at=now())
            )
        return bool(res.rowcount)

    def count(self, provider: str, subject: str) -> int:
        """How many sessions ``revoke_person`` would end: idle ones too."""
        with self._engine().begin() as c:
            return self._count(c, provider, subject)

    @staticmethod
    def _count(c: Any, provider: str, subject: str) -> int:
        theirs = and_(
            session_t.c.provider == provider,
            session_t.c.subject == subject,
            session_t.c.revoked_at.is_(None),
            session_t.c.expires_at > now(),
        )
        return len(c.execute(select(session_t.c.id).where(theirs)).all())

    def revoke_person(self, provider: str, subject: str) -> int:
        """End every session of theirs, one being created now too (``create``'s lock). How many
        there were, without those that had expired."""
        with self._lock, self._engine().begin() as c:
            n = self._count(c, provider, subject)
            c.execute(
                update(session_t)
                .where(
                    and_(
                        session_t.c.provider == provider,
                        session_t.c.subject == subject,
                        session_t.c.revoked_at.is_(None),
                    )
                )
                .values(revoked_at=now())
            )
        return n

    def sweep(self) -> int:
        """Delete expired sessions, revoked ones after a day, and people who haven't logged in
        for ``auth.people_keep_days``."""
        from hillab.service.auth import people

        t = now()
        self._swept = t
        with self._engine().begin() as c:
            res = c.execute(
                delete(session_t).where(
                    or_(
                        session_t.c.expires_at < t,
                        and_(
                            session_t.c.revoked_at.is_not(None),
                            session_t.c.revoked_at < t - 86400,
                        ),
                    )
                )
            )
            people.forget_old(c, self.auth.people_keep_days, t)
        for state, p in list(self.logins.items()):
            if t - p.created > LOGIN_TTL_S:
                self.logins.pop(state, None)
        for key, d in list(self.devices.items()):
            if t - d.created > DEVICE_TTL_S:
                self.devices.pop(key, None)
        return int(res.rowcount or 0)

    # -------------------------------------------------------------- checks
    def refusal(
        self,
        row: dict[str, Any],
        t: float,
        *,
        pins: Pins | None = None,
        access: AccessData | None = None,
    ) -> str | None:
        """Why this session can't be used now (None: it can). ``access``: the access file,
        already read."""
        if row["revoked_at"] is not None:
            return "revoked"
        if row["expires_at"] <= t:
            return "expired"
        if not any(p.name == row["provider"] for p in self.auth.providers):
            return "provider_removed"
        if access is None:
            access = self.access()
        if access.suspension(f"{row['provider']}:id/{row['subject']}") is not None:
            return "suspended"
        since = access.restored.get(f"{row['provider']}:id/{row['subject']}")
        if since is not None and row["created_at"] <= since:
            return "revoked"  # from before a suspension the CLI has lifted
        if not self.lets_in(row, access, pins=pins):
            return "not_allowed"
        # last: a stream goes on while its session is only idle (``still``)
        if row["kind"] == "web" and t - row["last_seen_at"] > parse_duration(
            self.auth.session.idle
        ):
            return "idle"
        return None

    def lets_in(self, row: dict[str, Any], access: AccessData, *, pins: Pins | None = None) -> bool:
        """Does the provider's allow-list, or an accepted invitation, let this person in now, by
        what a session's or a ``person`` row says of them? Suspensions aside."""
        from hillab.service.auth.oidc import allowed

        cfg = next((p for p in self.auth.providers if p.name == row["provider"]), None)
        if cfg is None:
            return False
        return access.is_admitted(f"{row['provider']}:id/{row['subject']}") or allowed(
            cfg.allow,
            login=row["login"],
            groups=groups_of(row),
            email=row["email"],
            email_verified=bool(row["email_verified"]),
            kind=cfg.kind,
            provider=cfg.name,
            subject=row["subject"],
            home=getattr(self.daemon, "home", None),
            pins=pins,
            hosted_domain=row["hosted_domain"],
        )

    def row_for(self, request: Any, bearer: str | None) -> dict[str, Any] | None:
        """The live session row behind a bearer or the cookie, refreshing ``last_seen_at``."""
        if self.daemon.config.auth is None:
            return None
        secret = bearer or request.cookies.get(COOKIE)
        if not secret or not secret.startswith(SESSION_PREFIX):
            return None
        t = now()
        if t - self._swept > SWEEP_EVERY_S:
            self.sweep()
        row = self._by_secret(secret)
        if row is None:
            return None
        if why := self.refusal(row, t):
            if why == "suspended":  # by the CLI, with no daemon to end it: restoring them later
                self.revoke(row["id"])  # must not bring it back
            return None
        if t - row["last_seen_at"] >= SEEN_EVERY_S:
            with self._engine().begin() as c:
                c.execute(
                    update(session_t).where(session_t.c.id == row["id"]).values(last_seen_at=t)
                )
            row["last_seen_at"] = t
        return row

    def resolve(self, request: Any, bearer: str | None) -> Principal | None:
        """The person behind a ``hlsess_`` bearer or the session cookie; None if there's none
        or it's expired, revoked or no longer allowed."""
        row = self.row_for(request, bearer)
        return self.principal(row) if row is not None else None

    def principal(self, row: dict[str, Any], *, access: AccessData | None = None) -> Principal:
        """A session's person, with the scopes, labs, projects and roles ``roles.grants`` gives
        them now. ``access``: the access file, already read."""
        from hillab.principal import Principal
        from hillab.service.auth import roles

        p = Principal(
            kind="person",
            id=f"{row['provider']}:id/{row['subject']}",
            name=f"{row['provider']}:{row['login']}",
            provider=row["provider"],
            login=row["login"],
            subject=row["subject"],
            groups=groups_of(row),
            authenticated_at=datetime.fromtimestamp(row["authenticated_at"], UTC),
            session_id=row["id"],
            labs=(),
            projects=(),
        )
        # with the home, so names are pinned to the provider's ids (decision 0016, 4.2)
        if access is None:
            access = self.access()
        return roles.grants(p, self.daemon.config, home=self.daemon.home, access=access)

    def again(self, principal: Principal, access: AccessData) -> Principal:
        """A request's caller with the rights they have now (``standing.again``)."""
        from hillab.service.auth import standing

        return standing.again(self, principal, access)

    def still(self, principal: Principal) -> bool:
        """May a stream opened by this person go on: their session is live, and their roles are
        what they were? Doesn't count as using the session."""
        from fastapi import HTTPException

        if principal.token is not None:
            from hillab.service.auth import standing

            try:
                return standing.still(self, principal)
            except HTTPException:  # the access file can't be read
                return False
        row = self.get(principal.session_id) if principal.session_id else None
        try:
            return (
                row is not None
                and self.refusal(row, now()) in (None, "idle")
                and self.principal(row).roles == principal.roles
            )
        except HTTPException:  # the access file can't be read
            return False

    def check_csrf(
        self, request: Any, principal: Principal, *, via_bearer: bool | None = None
    ) -> str | None:
        """Why a cookie-authenticated write is refused (None: allowed). A session that came
        from a (non-empty) bearer is exempt: a browser never sends one on its own.

        ``via_bearer``: whether the caller resolved the session from the bearer, not the
        cookie. Callers should pass it. None (older callers): exempt only if the request
        carries a non-empty bearer, so an empty ``Bearer `` header never skips the check."""
        if via_bearer is None:
            header = request.headers.get("authorization", "")
            via_bearer = header.startswith("Bearer ") and bool(
                header.removeprefix("Bearer ").strip()
            )
        if via_bearer:
            return None
        upgrade = request.headers.get("upgrade", "").lower() == "websocket"
        if request.method.upper() in SAFE_METHODS and not upgrade:
            return None
        from hillab.service.auth.oidc import origin

        if request.headers.get("origin", "") != origin(self.auth.public_url):
            return "cross-site request refused: Origin isn't this coordinator's"
        row = self.get(principal.session_id) if principal.session_id else None
        sent = request.headers.get(CSRF_HEADER.lower(), "")
        if upgrade and not sent:
            sent = request.query_params.get("csrf", "")
        if row is None or not sent or not secrets.compare_digest(sent, row["csrf"]):
            return f"cross-site request refused: send the session's {CSRF_HEADER} header"
        return None

    # -------------------------------------------------------------- pending logins
    def start_login(
        self, provider: str, next_path: str, *, invite: str | None = None
    ) -> tuple[str, str, str, str]:
        """A pending login: (state, PKCE verifier, nonce, the login cookie's value).
        ``invite``: the hash of the invitation it accepts."""
        self._room(self.logins, LOGIN_TTL_S)
        state, verifier, nonce, binding = (secrets.token_urlsafe(32) for _ in range(4))
        self.logins[state] = PendingLogin(
            provider=provider,
            verifier=verifier,
            nonce=nonce,
            next=next_path,
            binding=sha256(binding),
            created=now(),
            invite=invite,
        )
        return state, verifier, nonce, binding

    def take_login(self, state: str, binding: str | None, provider: str) -> PendingLogin | None:
        """The pending login for ``state``, used once: None if unknown, used, expired, for
        another provider or started by another browser."""
        p = self.logins.pop(state, None) if state else None
        if p is None or now() - p.created > LOGIN_TTL_S or p.provider != provider:
            return None
        if not binding or not secrets.compare_digest(sha256(binding), p.binding):
            return None
        return p

    @staticmethod
    def _room(table: dict[str, Any], ttl: float) -> None:
        t = now()
        for k, v in list(table.items()):
            if t - v.created > ttl:
                table.pop(k, None)
        # Full: the oldest pending one goes, never a refusal. Starting a login needs no
        # credential, so a refusal here would let anyone block everyone's logins (decision
        # 0027); now they'd have to start logins faster than a person finishes one.
        while len(table) >= MAX_PENDING:
            table.pop(min(table, key=lambda k: table[k].created))

    # -------------------------------------------------------------- device codes
    def start_device(self, request: Any, client: str | None) -> tuple[str, DeviceCode]:
        self._room(self.devices, DEVICE_TTL_S)
        addr, agent = _client(request)
        device_code = secrets.token_urlsafe(32)
        while True:
            raw = "".join(secrets.choice(USER_CODE_ALPHABET) for _ in range(8))
            user_code = f"{raw[:4]}-{raw[4:]}"
            if self.device_by_user_code(user_code) is None:
                break
        d = DeviceCode(
            user_code=user_code,
            created=now(),
            client_addr=addr,
            client_agent=(client or agent)[:200],
        )
        self.devices[sha256(device_code)] = d
        return device_code, d

    def device_by_user_code(self, user_code: str) -> DeviceCode | None:
        want = normalize_user_code(user_code)
        t = now()
        for d in self.devices.values():
            if d.user_code == want and t - d.created <= DEVICE_TTL_S:
                return d
        return None

    def device(self, device_code: str) -> tuple[str, DeviceCode] | None:
        key = sha256(device_code)
        d = self.devices.get(key)
        return (key, d) if d is not None else None


def normalize_user_code(code: str) -> str:
    raw = "".join(ch for ch in code.upper() if ch.isalnum())
    return f"{raw[:4]}-{raw[4:]}" if len(raw) == 8 else raw


def groups_of(row: dict[str, Any]) -> frozenset[tuple[str, str]]:
    try:
        return frozenset((str(n), str(i)) for n, i in json.loads(row.get("groups") or "[]"))
    except (ValueError, TypeError):
        return frozenset()


def session_json(row: dict[str, Any]) -> dict[str, Any]:
    """A session for the API: never its secret or hash."""
    return {
        "id": row["id"],
        "kind": row["kind"],
        "person": f"{row['provider']}:{row['login']}",
        "person_id": f"{row['provider']}:id/{row['subject']}",
        "created_at": iso_at(row["created_at"]),
        "authenticated_at": iso_at(row["authenticated_at"]),
        "expires_at": iso_at(row["expires_at"]),
        "last_seen_at": iso_at(row["last_seen_at"]),
        "client_addr": row["client_addr"],
        "client_agent": row["client_agent"],
    }
