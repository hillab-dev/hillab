"""Login providers: GitHub (OAuth 2.0), Google, Microsoft Entra ID and any other OpenID Connect
issuer (decision 0016, section 3.1; 0043, section 7).

Every kind runs the authorization code flow with PKCE (S256) and a ``state``; all but GitHub add
a ``nonce``. Each turns a code into the same :class:`Identity`. The coordinator talks to the
provider; the browser only carries the code back. Provider tokens never leave this module.

Each kind is one class (:data:`KINDS`) that owns what differs between them: its config checks,
the login flow, and which allow-list entries it can vouch for. The table is closed: a new kind
changes who may log in, so it is added here, with its review, not by a plug-in.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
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
GOOGLE_ISSUER = "https://accounts.google.com"
GOOGLE_GROUPS_API = "https://cloudidentity.googleapis.com/v1"
_GOOGLE_AUTH = "https://www.googleapis.com/auth"
GOOGLE_GROUPS_SCOPE = f"{_GOOGLE_AUTH}/cloud-identity.groups.readonly"  # the narrowest that works
ENTRA_LOGIN = "https://login.microsoftonline.com"
ENTRA_GRAPH = "https://graph.microsoft.com/v1.0"
# User.Read: the least Graph asks to list the signed-in person's own memberships
ENTRA_SCOPES = [*OIDC_SCOPES, "User.Read"]
# the tenant every personal Microsoft account is in: naming it is "consumers" by another name
ENTRA_CONSUMERS = "9188040d-6c67-4c5b-b112-36a304b66dad"
GROUP_PAGES = 50  # a list of groups longer than this many pages isn't read
HTTP_TIMEOUT_S = 10.0
CLOCK_SKEW_S = 300.0  # an ID token's iat may be this far in the future
LOOPBACK = ("127.0.0.1", "::1", "localhost")


@dataclass(frozen=True)
class Identity:
    """Who logged in, as the provider says."""

    provider: str  # the provider's name in config
    subject: str  # immutable: GitHub's numeric user id, an OIDC ``sub``, an Entra ``oid``
    login: str
    name: str | None = None
    email: str | None = None
    email_verified: bool = False
    groups: frozenset[tuple[str, str]] = field(default_factory=frozenset)  # (name, id)
    # why ``groups`` is empty or short of some, for people to read; None: it's all of them, as
    # far as the provider says
    groups_missing: str | None = None
    hosted_domain: str | None = None  # Google: the Workspace organization's domain (``hd``)


class LoginError(Exception):
    """A login that failed; ``reason`` is a short code for the audit log (never a secret)."""

    def __init__(self, reason: str, message: str = "", *, status: int | None = None):
        super().__init__(message or reason)
        self.reason = reason
        self.status = status  # the provider's HTTP status, if it answered with an error


# ------------------------------------------------------------------ PKCE and randomness
def random_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def pkce_challenge(verifier: str) -> str:
    """RFC 7636 S256: base64url(sha256(verifier)) without padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


# ------------------------------------------------------------------ HTTP
GITHUB_PAGES = 10  # of 100 orgs or teams each


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error: urllib would send the bearer on to wherever it points."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_direct = urllib.request.build_opener(_NoRedirect)


def _http(
    method: str,
    url: str,
    *,
    form: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    bearer: str | None = None,
    redirects: bool = True,
) -> Any:
    """A JSON request to the provider. Errors become LoginError without the response body,
    which can echo the code."""
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    if body is not None:
        data = json.dumps(body).encode()
    headers = {"Accept": "application/json", "User-Agent": "hillab"}
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        headers["Content-Type"] = "application/json"
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    # never with the person's token: urllib would send it on to wherever the redirect points
    send = urllib.request.urlopen if redirects and not bearer else _direct.open
    try:
        with send(req, timeout=HTTP_TIMEOUT_S) as resp:
            return json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            body = json.loads(e.read() or b"{}")
            if isinstance(body, dict) and isinstance(body.get("error"), str):
                detail = body["error"][:64]
        except ValueError:
            pass
        raise LoginError(
            "provider_error", f"provider answered {e.code} {detail}".strip(), status=e.code
        ) from None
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
    # how to write a person's immutable id after ``id/``, for error messages
    id_hint: ClassVar[str] = "<sub> (the ID token's sub)"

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

    @classmethod
    def domain(cls, mail: str | None, hosted_domain: str | None) -> str | None:
        """The domain ``allow.domains`` is checked against, lowercased. ``mail``: the verified
        email, if there is one."""
        return mail.rsplit("@", 1)[1] if mail is not None else None

    def refusal_hint(self, ident: Identity) -> str | None:
        """What someone the allow-list refused should know: what this provider didn't say, and
        what to set."""
        return None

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
        orgs, more_orgs = self._pages("/user/orgs", access)
        teams, more_teams = self._pages("/user/teams", access)
        for org in orgs:
            if isinstance(org, dict) and org.get("login"):
                groups.add((str(org["login"]), str(org.get("id"))))
        for team in teams:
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
            groups_missing="GitHub lists more orgs or teams than HIL Lab reads"
            if more_orgs or more_teams
            else None,
        )

    def _pages(self, path: str, access: str) -> tuple[list[Any], bool]:
        """Every entry of a GitHub list, and whether there were more than ``GITHUB_PAGES``."""
        out: list[Any] = []
        for page in range(1, GITHUB_PAGES + 1):
            got = _http("GET", f"{self.api}{path}?per_page=100&page={page}", bearer=access) or []
            out += got
            if len(got) < 100:
                return out, False
        return out, True


class OIDCProvider(IdentityProvider):
    """Any OpenID Connect issuer, by discovery."""

    kind = "oidc"
    default_scopes: ClassVar[list[str]] = OIDC_SCOPES

    @classmethod
    def config_errors(cls, p: ProviderConfig, where: str) -> list[str]:
        errors = [] if p.issuer else [f"{where}.issuer: an oidc provider needs its issuer URL"]
        errors += _insecure(where, ("issuer", p.issuer))
        return errors + cls._allow_errors(p, where)

    @classmethod
    def _allow_errors(cls, p: ProviderConfig, where: str) -> list[str]:
        errors = []
        bare = [u for u in p.allow.users if "@" not in u and not u.startswith(SUBJECT_PREFIX)]
        if bare:
            errors.append(
                f"{where}.allow.users: {', '.join(bare)}: an {cls.kind} provider's user name isn't "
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
                "scope": " ".join(self.config.scopes or self.default_scopes),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )

    def redeem(
        self, code: str, redirect_uri: str, verifier: str, nonce: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """The token endpoint's answer to a code, and its ID token's checked claims."""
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
        return tok, self.check_id_token(str(tok["id_token"]), nonce)

    def exchange(self, code: str, redirect_uri: str, verifier: str, nonce: str) -> Identity:
        disc = self.discovery()
        tok, claims = self.redeem(code, redirect_uri, verifier, nonce)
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

    def issued(self, iss: str) -> bool:
        """Is this ID token's ``iss`` this provider's?"""
        return iss.rstrip("/") == self.issuer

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
        if not self.issued(str(claims.get("iss", ""))):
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


class HostedProvider(OIDCProvider):
    """An OpenID Connect provider whose issuer HIL Lab knows, so its config doesn't name one.
    Everything about a person comes from the ID token, never from the userinfo endpoint."""

    needed_scopes: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def config_errors(cls, p: ProviderConfig, where: str) -> list[str]:
        errors = []
        if p.issuer:
            errors.append(f"{where}.issuer: remove it; HIL Lab knows the issuer of {cls.kind}")
        if not p.client_secret:
            errors.append(f"{where}.client_secret: {cls.kind} needs one (env:NAME)")
        if p.groups_claim != "groups":
            errors.append(f"{where}.groups_claim: only for oidc providers; remove it")
        gone = [s for s in cls.needed_scopes if s not in (p.scopes or cls.default_scopes)]
        if gone:
            errors.append(f"{where}.scopes: must include {', '.join(gone)}")
        return errors + cls._allow_errors(p, where)

    def refusal_hint(self, ident: Identity) -> str | None:
        return ident.groups_missing if self.config.allow.groups else None


class GoogleProvider(HostedProvider):
    """Google accounts. https://developers.google.com/identity/openid-connect/openid-connect

    Google's ID token never has groups. They're read with the person's own access token, if
    ``scopes`` asks for that (:data:`GOOGLE_GROUPS_SCOPE`): no service account, and so no key to
    keep or sign with.
    """

    kind = "google"
    needed_scopes = ("openid", "email")
    pins_groups = True  # a group's address can be deleted and taken by a new group
    GROUP_SCOPES = frozenset(
        {GOOGLE_GROUPS_SCOPE}
        | {f"{_GOOGLE_AUTH}/{s}" for s in ("cloud-identity.groups", "cloud-identity")}
        | {f"{_GOOGLE_AUTH}/cloud-platform"}
    )

    @classmethod
    def config_errors(cls, p: ProviderConfig, where: str) -> list[str]:
        errors = super().config_errors(p, where)
        gmail = {"gmail.com", "googlemail.com"} & {d.lower().lstrip("@") for d in p.allow.domains}
        if gmail:
            errors.append(
                f"{where}.allow.domains: {', '.join(sorted(gmail))} isn't an organization's "
                "domain; list people's addresses in allow.users"
            )
        odd = [g for g in p.allow.groups if "@" in g or "/" not in g]
        if odd:
            errors.append(
                f"{where}.allow.groups: {', '.join(odd)}: write a Google group as "
                "<domain>/<name>: firmware@acme.com is acme.com/firmware"
            )
        if p.allow.groups and not cls.GROUP_SCOPES & set(p.scopes or ()):
            errors.append(
                f"{where}.allow.groups: Google doesn't send groups; to have HIL Lab read them, "
                f"set scopes: [{', '.join([*OIDC_SCOPES, GOOGLE_GROUPS_SCOPE])}]"
            )
        return errors

    @classmethod
    def domain(cls, mail: str | None, hosted_domain: str | None) -> str | None:
        # "You also can't rely on the domain of the email claim to identify users of Google
        # Workspace or Cloud organizations; use the hd claim instead." (the page above)
        return hosted_domain

    @property
    def issuer(self) -> str:
        return GOOGLE_ISSUER

    def issued(self, iss: str) -> bool:
        # the page above: "https://accounts.google.com or accounts.google.com"
        return iss in (self.issuer, self.issuer.split("://", 1)[1])

    def exchange(self, code: str, redirect_uri: str, verifier: str, nonce: str) -> Identity:
        tok, claims = self.redeem(code, redirect_uri, verifier, nonce)
        hd = str(claims.get("hd") or "").lower() or None
        email = str(claims.get("email") or "") or None
        # Google is only authoritative for Gmail and Workspace addresses. Any other was checked
        # once, when the account was made, and may have a new owner since.
        # https://developers.google.com/identity/gsi/web/guides/verify-google-id-token
        verified = (
            email is not None
            and claims.get("email_verified") in (True, "true")  # Google's own example has "true"
            and (hd is not None or email.lower().endswith("@gmail.com"))
        )
        groups, missing = self._groups(tok, email if verified else None)
        sub = str(claims["sub"])
        return Identity(
            provider=self.name,
            subject=sub,
            login=email if verified and email else sub,
            name=claims.get("name"),
            email=email,
            email_verified=verified,
            groups=groups,
            groups_missing=missing,
            hosted_domain=hd,
        )

    def _groups(
        self, tok: dict[str, Any], email: str | None
    ) -> tuple[frozenset[tuple[str, str]], str | None]:
        none: frozenset[tuple[str, str]] = frozenset()
        asked = set(self.config.scopes or ())
        if not self.GROUP_SCOPES & asked:
            return none, "Google doesn't send groups, and HIL Lab isn't set up to ask for them."
        # people can untick a scope; without "scope" in the answer, all were granted (RFC 6749 5.1)
        granted = set(str(tok["scope"]).split()) if tok.get("scope") else asked
        if not self.GROUP_SCOPES & granted or not tok.get("access_token"):
            return none, "HIL Lab wasn't given access to this person's Google groups at login."
        if email is None:
            return (
                none,
                "Google can't vouch for this account's address, so its groups weren't read.",
            )
        token = str(tok["access_token"])
        try:
            # direct and nested groups. 403 without an Enterprise or Cloud Identity Premium
            # edition, or if the person can't see the members of one of them.
            # https://docs.cloud.google.com/identity/docs/reference/rest/v1/groups.memberships/searchTransitiveGroups
            return self._search("searchTransitiveGroups", token, email), None
        except LoginError as e:
            if e.status != 403:
                return none, f"Google's groups couldn't be read ({e})."
        try:
            # any edition, but only direct groups, and it leaves out those whose members the
            # person can't see without saying so. Every one it lists is real.
            # https://docs.cloud.google.com/identity/docs/reference/rest/v1/groups.memberships/searchDirectGroups
            return self._search("searchDirectGroups", token, email), (
                "Some Google groups may be missing: only those this person is directly in, and "
                "whose members they can see, could be read."
            )
        except LoginError as e:
            return none, f"Google's groups couldn't be read ({e})."

    def _search(self, method: str, token: str, email: str) -> frozenset[tuple[str, str]]:
        """The person's groups: ``("acme.com/firmware", "groups/<id>")`` for
        firmware@acme.com, as a role's subject never has an email in it."""
        member = email.replace("\\", "\\\\").replace("'", "\\'")  # it goes in a CEL string
        params = {
            "query": f"member_key_id == '{member}' && "
            "'cloudidentity.googleapis.com/groups.discussion_forum' in labels",
            "pageSize": "200",
        }
        found: set[tuple[str, str]] = set()
        for _ in range(GROUP_PAGES):
            url = _with_query(f"{GOOGLE_GROUPS_API}/groups/-/memberships:{method}", params)
            got = _http("GET", url, bearer=token, redirects=False)
            rows = got.get("memberships", []) if isinstance(got, dict) else None
            if not isinstance(rows, list):
                raise LoginError("bad_groups", "the answer isn't a list of groups")
            for g in rows:
                key = g.get("groupKey") if isinstance(g, dict) else None
                if not isinstance(key, dict) or key.get("namespace") or not g.get("group"):
                    continue  # not a Google group: one mapped from another directory
                name, at, domain = str(key.get("id", "")).lower().rpartition("@")
                if at:
                    found.add((f"{domain}/{name}", str(g["group"])))
            if not got.get("nextPageToken"):
                return frozenset(found)
            params["pageToken"] = str(got["nextPageToken"])
        raise LoginError("bad_groups", "there are too many")

    def refusal_hint(self, ident: Identity) -> str | None:
        allow = self.config.allow
        if any("@" in u for u in allow.users) and not ident.email_verified:
            return (
                "Google can't vouch for this account's address, because it's neither Gmail nor "
                f"Google Workspace. An admin can allow it as {SUBJECT_PREFIX}{ident.subject}."
            )
        if allow.domains and ident.hosted_domain is None:
            return "This Google account isn't in a Google Workspace organization."
        return super().refusal_hint(ident)


_GUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _is_guid(value: Any) -> bool:
    return isinstance(value, str) and _GUID.fullmatch(value) is not None


class EntraProvider(HostedProvider):
    """Microsoft Entra ID (Azure AD), one tenant of the global cloud.
    https://learn.microsoft.com/en-us/entra/identity-platform/id-token-claims-reference

    A person's id is the ``oid`` claim, not ``sub``. Both are immutable and never reused, but
    ``sub`` differs for each app registration, so it's shown nowhere and changes when the app is
    registered again. ``oid`` is the Object ID the Entra admin center shows.
    """

    kind = "entra"
    default_scopes = ENTRA_SCOPES
    needed_scopes = ("openid", "profile", "email")  # oid comes with profile
    id_hint = "<object id> (the person's Object ID in Entra)"

    @classmethod
    def config_errors(cls, p: ProviderConfig, where: str) -> list[str]:
        errors = super().config_errors(p, where)
        tenant = (p.tenant or "").lower()
        if tenant in ("common", "organizations", "consumers", ENTRA_CONSUMERS):
            errors.append(
                f"{where}.tenant: {p.tenant} would let in accounts from outside your "
                "organization; set your own Directory (tenant) ID"
            )
        elif not _is_guid(tenant):
            errors.append(
                f"{where}.tenant: set your Directory (tenant) ID, from the app registration's "
                "Overview page (a domain name won't do)"
            )
        ids = [u for u in p.allow.users if u.startswith(SUBJECT_PREFIX)]
        odd = [u for u in ids if not _is_guid(u[len(SUBJECT_PREFIX) :])]
        if odd:
            errors.append(
                f"{where}.allow.users: {', '.join(odd)}: use {SUBJECT_PREFIX} and the person's "
                "Object ID in Entra, in lower case"
            )
        names = [g for g in p.allow.groups if not _is_guid(g.lower())]
        if names:
            errors.append(
                f"{where}.allow.groups: {', '.join(names)}: Entra sends groups by id; list "
                "each group's Object ID"
            )
        return errors

    @property
    def tenant(self) -> str:
        return (self.config.tenant or "").lower()

    @property
    def issuer(self) -> str:
        return f"{ENTRA_LOGIN}/{self.tenant}/v2.0"

    def check_id_token(self, id_token: str, nonce: str, now: float | None = None) -> dict[str, Any]:
        claims = super().check_id_token(id_token, nonce, now)
        if not self.tenant or str(claims.get("tid", "")).lower() != self.tenant:
            raise LoginError("wrong_tenant", "the ID token is from another tenant")
        if not _is_guid(str(claims.get("oid", "")).lower()):
            raise LoginError("bad_id_token", "the ID token has no oid")
        return claims

    def exchange(self, code: str, redirect_uri: str, verifier: str, nonce: str) -> Identity:
        tok, claims = self.redeem(code, redirect_uri, verifier, nonce)
        oid = str(claims["oid"]).lower()
        email = str(claims.get("email") or "") or None
        # Entra has no email_verified, and a single-tenant app is sent addresses nobody has
        # checked. Only xms_edov says the domain's owner is verified; it's documented as a
        # boolean, so nothing else counts.
        # https://learn.microsoft.com/en-us/graph/applications-authenticationbehaviors
        # https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims-reference
        verified = email is not None and claims.get("xms_edov") is True
        groups, missing = self._groups(tok, claims)
        login = claims.get("preferred_username") or (verified and email) or oid
        return Identity(
            provider=self.name,
            subject=oid,
            login=str(login),
            name=claims.get("name"),
            email=email,
            email_verified=verified,
            groups=groups,
            groups_missing=missing,
        )

    def _groups(
        self, tok: dict[str, Any], claims: dict[str, Any]
    ) -> tuple[frozenset[tuple[str, str]], str | None]:
        names = claims.get("_claim_names")
        if (isinstance(names, dict) and "groups" in names) or claims.get("hasgroups"):
            return self._ask_graph(str(tok.get("access_token") or ""))
        raw = claims.get("groups")
        if not isinstance(raw, list):
            return frozenset(), (
                "Entra sent no groups. Either this person is in none, or the app registration "
                "has no groups claim."
            )
        ids = [g.lower() for g in raw if isinstance(g, str) and _is_guid(g.lower())]
        return frozenset((g, g) for g in ids), (
            None
            if len(ids) == len(raw)
            else "Entra sent some groups by name, which HIL Lab ignores: set the app "
            "registration's groups claim to send Group ID."
        )

    def _ask_graph(self, token: str) -> tuple[frozenset[tuple[str, str]], str | None]:
        """All the person's groups, when there are too many for the token (over 200). The token
        then names a URL to ask (``_claim_sources``); we never use it, only that it's there.
        https://learn.microsoft.com/en-us/graph/api/directoryobject-getmemberobjects"""
        try:
            got = _http(
                "POST",
                f"{ENTRA_GRAPH}/me/getMemberObjects",
                body={"securityEnabledOnly": False},
                bearer=token,
                redirects=False,
            )
            ids = got.get("value") if isinstance(got, dict) else None
            if not isinstance(ids, list) or "@odata.nextLink" in got:
                raise LoginError("bad_groups", "the answer isn't a whole list")
        except LoginError as e:
            return frozenset(), (
                "This person is in too many groups for Entra to send, and Microsoft Graph didn't "
                f"list them ({e}). Check that the app registration has the delegated permission "
                "User.Read, or send only the groups assigned to the application."
            )
        return frozenset((g.lower(), g.lower()) for g in ids if isinstance(g, str)), None

    def refusal_hint(self, ident: Identity) -> str | None:
        allow = self.config.allow
        by_mail = allow.domains or any("@" in u for u in allow.users)
        if by_mail and not ident.email_verified:
            return (
                "Entra didn't say this account's email address is verified. An admin can add the "
                "optional claims email and xms_edov to the app registration's ID token, or allow "
                f"this account as {SUBJECT_PREFIX}{ident.subject}."
            )
        return super().refusal_hint(ident)


KINDS: dict[str, type[IdentityProvider]] = {
    cls.kind: cls for cls in (GitHubProvider, GoogleProvider, EntraProvider, OIDCProvider)
}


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
    hosted_domain: str | None = None,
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
    domain = cls.domain(mail, hosted_domain)
    return domain is not None and domain in {d.lower().lstrip("@") for d in allow.domains}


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
        hosted_domain=ident.hosted_domain,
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
        if p.tenant and p.kind != "entra":
            errors.append(f"{where}.tenant: only for entra providers; it limits nothing here")
        errors += KINDS[p.kind].config_errors(p, where)
    return errors
