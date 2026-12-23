"""Login providers: GitHub (OAuth 2.0) and OpenID Connect (decision 0016, section 3.1).

Both kinds run the authorization code flow with PKCE (S256) and a ``state``; ``oidc`` adds a
``nonce``. Each turns a code into the same :class:`Identity`. The coordinator talks to the
provider; the browser only carries the code back. Provider tokens never leave this module.

Each kind is one class (:data:`KINDS`) that owns what differs between them: its config checks,
the login flow, and which allow-list entries it can vouch for. The table is closed: a new kind
changes who may log in, so it is added here, with its review, not by a plug-in.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from pathlib import Path

    from hillab.home import AllowConfig, Config, Home, ProviderConfig
    from hillab.service.auth.roles import Pins

GITHUB_WEB = "https://github.com"
GITHUB_API = "https://api.github.com"
GITHUB_SCOPES = ["read:user", "read:org"]
OIDC_SCOPES = ["openid", "profile", "email"]
HTTP_TIMEOUT_S = 10.0
CLOCK_SKEW_S = 300.0  # an ID token's iat may be this far in the future
LOOPBACK = ("127.0.0.1", "::1", "localhost")


@dataclass(frozen=True)
class Identity:
    """Who logged in, as the provider says."""

    provider: str  # the provider's name in config
    subject: str  # immutable: GitHub's numeric user id, an OIDC ``sub``
    login: str
    name: str | None = None
    email: str | None = None
    email_verified: bool = False
    groups: frozenset[tuple[str, str]] = field(default_factory=frozenset)  # (name, id)


class LoginError(Exception):
    """A login that failed; ``reason`` is a short code for the audit log (never a secret)."""

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


# ------------------------------------------------------------------ PKCE and randomness
def random_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def pkce_challenge(verifier: str) -> str:
    """RFC 7636 S256: base64url(sha256(verifier)) without padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


# ------------------------------------------------------------------ HTTP
def _http(
    method: str,
    url: str,
    *,
    form: dict[str, str] | None = None,
    bearer: str | None = None,
) -> Any:
    """A JSON request to the provider. Errors become LoginError without the response body,
    which can echo the code."""
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    headers = {"Accept": "application/json", "User-Agent": "hillab"}
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            return json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            body = json.loads(e.read() or b"{}")
            if isinstance(body, dict) and isinstance(body.get("error"), str):
                detail = body["error"][:64]
        except ValueError:
            pass
        raise LoginError("provider_error", f"provider answered {e.code} {detail}".strip()) from None
    except (OSError, ValueError) as e:
        raise LoginError(
            "provider_unreachable", f"provider unreachable: {type(e).__name__}"
        ) from None


def secure_url(url: str) -> bool:
    """An https URL, or http to a loopback address (a provider on this machine)."""
    u = urllib.parse.urlsplit(url)
    if not u.hostname:
        return False
    return u.scheme == "https" or (u.scheme == "http" and u.hostname in LOOPBACK)


def _with_query(url: str, params: dict[str, str]) -> str:
    sep = "&" if "?" in url else "?"
    return url + sep + urllib.parse.urlencode(params)


# ------------------------------------------------------------------ providers
class IdentityProvider:
    """One configured provider."""

    kind: ClassVar[str] = ""
    # a bare name in allow.users (or a role's provider:login) may match the login: only if the
    # provider doesn't let people choose their own
    stable_logins: ClassVar[bool] = False
    # allow-list group names are pinned to the provider's immutable group id (roles.Pins)
    pins_groups: ClassVar[bool] = False

    def __init__(self, config: ProviderConfig):
        self.config = config
        self.name = config.name

    @classmethod
    def config_errors(cls, p: ProviderConfig, where: str) -> list[str]:
        """This kind's own checks of a provider's settings and allow-list."""
        return []

    @classmethod
    def wanted_groups(cls, allow: AllowConfig) -> set[str]:
        """The allow-list's group names this kind matches against an identity's groups,
        lowercased."""
        return {g.lower() for g in allow.groups}

    def authorize_url(self, redirect_uri: str, state: str, challenge: str, nonce: str) -> str:
        raise NotImplementedError

    def exchange(self, code: str, redirect_uri: str, verifier: str, nonce: str) -> Identity:
        raise NotImplementedError


class GitHubProvider(IdentityProvider):
    """GitHub's OAuth 2.0 (not OIDC): a small adapter producing an Identity."""

    kind = "github"
    stable_logins = True  # a GitHub login is unique, pinned to the user's id
    pins_groups = True

    @classmethod
    def config_errors(cls, p: ProviderConfig, where: str) -> list[str]:
        errors = _insecure(where, ("web", p.web), ("api", p.api))
        if any("@" in u for u in p.allow.users):
            errors.append(f"{where}.allow.users: GitHub doesn't give a verified email; list logins")
        if p.allow.domains:
            errors.append(
                f"{where}.allow.domains: GitHub doesn't give a verified email; "
                "use users, orgs or teams"
            )
        if p.allow.groups:
            errors.append(f"{where}.allow.groups: for oidc providers; GitHub has orgs and teams")
        return errors

    @classmethod
    def wanted_groups(cls, allow: AllowConfig) -> set[str]:
        # an org is "acme", a team "acme/fw"
        return {o.lower() for o in allow.orgs if "/" not in o} | {
            t.lower() for t in allow.teams if "/" in t
        }

    @property
    def web(self) -> str:
        return (self.config.web or GITHUB_WEB).rstrip("/")

    @property
    def api(self) -> str:
        return (self.config.api or GITHUB_API).rstrip("/")

    def authorize_url(self, redirect_uri: str, state: str, challenge: str, nonce: str) -> str:
        return _with_query(
            f"{self.web}/login/oauth/authorize",
            {
                "client_id": self.config.client_id,
                "redirect_uri": redirect_uri,
                "scope": " ".join(self.config.scopes or GITHUB_SCOPES),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "allow_signup": "false",
            },
        )

    def exchange(self, code: str, redirect_uri: str, verifier: str, nonce: str) -> Identity:
        tok = _http(
            "POST",
            f"{self.web}/login/oauth/access_token",
            form={
                "client_id": self.config.client_id,
                "client_secret": self.config.secret() or "",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
        )
        if not isinstance(tok, dict) or not tok.get("access_token"):
            err = tok.get("error") if isinstance(tok, dict) else None
            raise LoginError("code_rejected", f"GitHub refused the code ({err or 'no token'})")
        access = str(tok["access_token"])
        user = _http("GET", f"{self.api}/user", bearer=access)
        if not isinstance(user, dict) or user.get("id") is None or not user.get("login"):
            raise LoginError("bad_userinfo", "GitHub's /user had no id or login")
        groups: set[tuple[str, str]] = set()
        for org in _http("GET", f"{self.api}/user/orgs?per_page=100", bearer=access) or []:
            if isinstance(org, dict) and org.get("login"):
                groups.add((str(org["login"]), str(org.get("id"))))
        for team in _http("GET", f"{self.api}/user/teams?per_page=100", bearer=access) or []:
            if not isinstance(team, dict):
                continue
            org = (team.get("organization") or {}).get("login")
            if org and team.get("slug"):
                groups.add((f"{org}/{team['slug']}", str(team.get("id"))))
        return Identity(
            provider=self.name,
            subject=str(user["id"]),
            login=str(user["login"]),
            name=user.get("name"),
            email=user.get("email"),
            email_verified=False,  # /user's email isn't known to be verified
            groups=frozenset(groups),
        )


class OIDCProvider(IdentityProvider):
    """Any OpenID Connect issuer, by discovery."""

    kind = "oidc"

    @classmethod
    def config_errors(cls, p: ProviderConfig, where: str) -> list[str]:
        errors = [] if p.issuer else [f"{where}.issuer: an oidc provider needs its issuer URL"]
        errors += _insecure(where, ("issuer", p.issuer))
        bare = [u for u in p.allow.users if "@" not in u and not u.startswith(SUBJECT_PREFIX)]
        if bare:
            errors.append(
                f"{where}.allow.users: {', '.join(bare)}: an oidc provider's user name isn't "
                f"its to vouch for; list a verified email or {SUBJECT_PREFIX}<subject>"
            )
        if p.allow.orgs or p.allow.teams:
            errors.append(f"{where}.allow: orgs and teams are GitHub's; use groups")
        return errors

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        self._discovery: dict[str, Any] | None = None

    @property
    def issuer(self) -> str:
        assert self.config.issuer
        return self.config.issuer.rstrip("/")

    def discovery(self) -> dict[str, Any]:
        if self._discovery is None:
            doc = _http("GET", f"{self.issuer}/.well-known/openid-configuration")
            if not isinstance(doc, dict):
                raise LoginError("bad_discovery", "the issuer's discovery document isn't JSON")
            if str(doc.get("issuer", "")).rstrip("/") != self.issuer:
                raise LoginError("bad_discovery", "the discovery document names another issuer")
            for key in ("authorization_endpoint", "token_endpoint"):
                if not doc.get(key):
                    raise LoginError("bad_discovery", f"the discovery document has no {key}")
            # the code, the client secret and the access token go to these: never in clear
            for key in ("token_endpoint", "userinfo_endpoint"):
                if doc.get(key) and not secure_url(str(doc[key])):
                    raise LoginError("bad_discovery", f"the discovery document's {key} isn't https")
            self._discovery = doc
        return self._discovery

    def authorize_url(self, redirect_uri: str, state: str, challenge: str, nonce: str) -> str:
        return _with_query(
            str(self.discovery()["authorization_endpoint"]),
            {
                "response_type": "code",
                "client_id": self.config.client_id,
                "redirect_uri": redirect_uri,
                "scope": " ".join(self.config.scopes or OIDC_SCOPES),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )

    def exchange(self, code: str, redirect_uri: str, verifier: str, nonce: str) -> Identity:
        disc = self.discovery()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": self.config.client_id,
            "code_verifier": verifier,
        }
        if self.config.secret():
            form["client_secret"] = self.config.secret() or ""
        tok = _http("POST", str(disc["token_endpoint"]), form=form)
        if not isinstance(tok, dict) or not tok.get("id_token"):
            raise LoginError("code_rejected", "the token endpoint gave no ID token")
        claims = self.check_id_token(str(tok["id_token"]), nonce)
        info: dict[str, Any] = {}
        if disc.get("userinfo_endpoint") and tok.get("access_token"):
            got = _http("GET", str(disc["userinfo_endpoint"]), bearer=str(tok["access_token"]))
            # OIDC Core 5.3.2: userinfo's sub must be the ID token's, or it's discarded
            if isinstance(got, dict) and got.get("sub") == claims["sub"]:
                info = got
        merged = {**info, **claims}
        raw_groups = merged.get(self.config.groups_claim) or info.get(self.config.groups_claim)
        groups = (
            frozenset((str(g), str(g)) for g in raw_groups)
            if isinstance(raw_groups, list)
            else frozenset()
        )
        sub = str(claims["sub"])
        verified = merged.get("email_verified") is True
        # an unverified email is anyone's to claim: never a login
        login = merged.get("preferred_username") or (verified and merged.get("email")) or sub
        return Identity(
            provider=self.name,
            subject=sub,
            login=str(login),
            name=merged.get("name"),
            email=merged.get("email"),
            email_verified=verified,
            groups=groups,
        )

    def check_id_token(self, id_token: str, nonce: str, now: float | None = None) -> dict[str, Any]:
        """The ID token's claims, after the checks of OIDC Core 3.1.3.7.

        The signature isn't checked: the token came straight from the token endpoint over
        TLS, authenticated by our client secret, which OIDC Core 3.1.3.7 (item 6) allows in
        place of validating it. So no JWKS and no crypto dependency. Everything else is.
        """
        parts = id_token.split(".")
        if len(parts) != 3:
            raise LoginError("bad_id_token", "the ID token isn't a JWT")
        try:
            pad = "=" * (-len(parts[1]) % 4)
            claims = json.loads(base64.urlsafe_b64decode(parts[1] + pad))
        except ValueError:
            raise LoginError("bad_id_token", "the ID token's claims aren't JSON") from None
        if not isinstance(claims, dict) or not claims.get("sub"):
            raise LoginError("bad_id_token", "the ID token has no sub")
        if str(claims.get("iss", "")).rstrip("/") != self.issuer:
            raise LoginError("wrong_issuer", "the ID token is from another issuer")
        aud = claims.get("aud")
        auds = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
        if self.config.client_id not in auds:
            raise LoginError("wrong_audience", "the ID token isn't for this client")
        azp = claims.get("azp")
        if (len(auds) > 1 or azp is not None) and azp != self.config.client_id:
            raise LoginError("wrong_audience", "the ID token's azp isn't this client")
        t = time.time() if now is None else now
        exp, iat = claims.get("exp"), claims.get("iat")
        if not isinstance(exp, int | float) or exp <= t:
            raise LoginError("expired_id_token", "the ID token has expired")
        if not isinstance(iat, int | float) or iat > t + CLOCK_SKEW_S:
            raise LoginError("bad_id_token", "the ID token's iat is missing or in the future")
        if not isinstance(claims.get("nonce"), str) or not secrets.compare_digest(
            claims["nonce"], nonce
        ):
            raise LoginError("wrong_nonce", "the ID token's nonce isn't this login's")
        return claims


KINDS: dict[str, type[IdentityProvider]] = {cls.kind: cls for cls in (GitHubProvider, OIDCProvider)}


def provider(config: ProviderConfig) -> IdentityProvider:
    return KINDS[config.kind](config)


def _insecure(where: str, *urls: tuple[str, str | None]) -> list[str]:
    return [
        f"{where}.{name}: must be https:// (only a loopback address may be http)"
        for name, url in urls
        if url and not secure_url(url)
    ]


# ------------------------------------------------------------------ the allow-list
SUBJECT_PREFIX = "id/"  # an allow.users entry naming the provider's subject: id/<sub>


def allowed(
    allow: AllowConfig,
    *,
    login: str,
    groups: frozenset[tuple[str, str]] | set[tuple[str, str]],
    email: str | None,
    email_verified: bool,
    kind: str,
    provider: str | None = None,
    subject: str | None = None,
    home: Home | Path | None = None,
    pins: Pins | None = None,
) -> bool:
    """May this person log in through the provider? Checked at login and on every request.

    A ``users`` entry with ``@`` matches only an email the provider says is verified, never a
    login; ``id/<subject>`` matches the provider's immutable id. A bare name matches a GitHub
    login only: an OIDC provider's ``preferred_username`` may be anyone's to set (a config
    error, see ``validate_config``). With ``home``, a user, GitHub org or team name that matches is pinned to the
    provider's immutable id, as role subjects are (``roles.Pins``): if the name later comes
    with another id (a rename handed it to someone else), it no longer matches. ``pins``: use
    these instead (a ``roles.PinsSnapshot``, to look without pinning or auditing).
    """
    if pins is None and home is not None and provider:
        from hillab.service.auth.roles import Pins

        pins = Pins.at(home)

    def pinned(key: str, ident: str | None) -> bool:
        if pins is None or provider is None:
            return True
        if not ident or ident == "None":
            return False  # no immutable id to pin the name to
        other = pins.check(f"{provider}:{key}", ident)
        if other is not None and pins.writes:
            _pin_mismatch(f"{provider}:{key}", other, ident, provider, subject, login)
        return other is None

    cls = KINDS[kind]
    mail = email.lower() if email and email_verified and "@" in email else None
    for u in allow.users:
        name = u.lower()
        if u.startswith(SUBJECT_PREFIX):
            if subject and u[len(SUBJECT_PREFIX) :] == subject:
                return True
        elif "@" in name:
            if mail is not None and name == mail:
                return True
        elif cls.stable_logins and name == login.lower() and pinned(name, subject):
            # an OIDC login name (preferred_username) is the person's to choose: never matched
            return True
    by_name: dict[str, str] = {}
    for name, gid in groups:
        by_name.setdefault(name.lower(), gid)
    for name in sorted(cls.wanted_groups(allow) & set(by_name)):
        if not cls.pins_groups or pinned(f"@{name}", by_name[name]):
            return True
    if mail is not None:
        domain = mail.rsplit("@", 1)[1]
        if domain in {d.lower().lstrip("@") for d in allow.domains}:
            return True
    return False


def _pin_mismatch(
    key: str, pinned: str, seen: str, provider: str, subject: str | None, login: str
) -> None:
    import logging

    logging.getLogger("hillab.service.auth").warning(
        "%s:%s: allow-list name %s is pinned to id %s, not %s: not allowed by it",
        provider,
        login,
        key,
        pinned,
        seen,
    )
    try:
        from hillab import audit
        from hillab.principal import Principal

        who = Principal(
            kind="person",
            id=f"{provider}:id/{subject}",
            name=f"{provider}:{login}",
            provider=provider,
            login=login,
            subject=subject,
        )
        audit.emit(
            "auth.pin_mismatch",
            actor=who,
            subject=audit.Subject("person", who.id),
            name=key,
            pinned_id=pinned,
            seen_id=seen,
            where="allow",
        )
    except Exception as e:  # best effort
        logging.getLogger("hillab.service.auth").warning("audit auth.pin_mismatch: %s", e)


def identity_allowed(
    ident: Identity, config: ProviderConfig, home: Home | Path | None = None
) -> bool:
    return allowed(
        config.allow,
        login=ident.login,
        groups=ident.groups,
        email=ident.email,
        email_verified=ident.email_verified,
        kind=config.kind,
        provider=config.name,
        subject=ident.subject,
        home=home,
    )


# ------------------------------------------------------------------ config checks
def origin(url: str) -> str:
    """``scheme://host[:port]`` of a URL, lowercased, without a default port."""
    u = urllib.parse.urlsplit(url)
    host = (u.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    port = u.port
    default = {"http": 80, "https": 443}.get(u.scheme.lower())
    return f"{u.scheme.lower()}://{host}" + (f":{port}" if port and port != default else "")


def validate_config(config: Config) -> list[str]:
    """Errors in ``auth:`` (a provider without an allow-list, a non-https public_url...)."""
    auth = config.auth
    if auth is None:
        return []
    from hillab.util.timefmt import parse_duration

    errors: list[str] = []
    if not config.api.listen:
        errors.append("auth: needs api.listen (people log in over the TCP listener)")
    u = urllib.parse.urlsplit(auth.public_url)
    if u.scheme not in ("http", "https") or not u.hostname:
        errors.append(f"auth.public_url: not a URL: {auth.public_url!r}")
    elif u.scheme != "https" and u.hostname not in LOOPBACK:
        errors.append("auth.public_url: must be https:// (only a loopback address may be http)")
    elif u.path not in ("", "/") or u.query or u.fragment:
        errors.append("auth.public_url: the coordinator's origin only, without a path")
    for path, value in (
        ("auth.fresh", auth.fresh),
        ("auth.session.lifetime", auth.session.lifetime),
        ("auth.session.idle", auth.session.idle),
        ("auth.session.cli_lifetime", auth.session.cli_lifetime),
    ):
        try:
            if parse_duration(value) <= 0:
                errors.append(f"{path}: must be more than 0")
        except ValueError as e:
            errors.append(f"{path}: {e}")
    seen: set[str] = set()
    for i, p in enumerate(auth.providers):
        where = f"auth.providers[{i}] ({p.name})"
        if p.name in seen:
            errors.append(f"{where}: a second provider named {p.name!r}")
        seen.add(p.name)
        if p.allow.empty():
            errors.append(
                f"{where}.allow: needs users, orgs, teams, groups or domains "
                "(without one, anyone with an account could log in)"
            )
        errors += KINDS[p.kind].config_errors(p, where)
    return errors
