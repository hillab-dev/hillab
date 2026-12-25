"""A fake login provider for tests: OpenID Connect and GitHub-shaped OAuth on 127.0.0.1.

It auto-approves ``idp.user`` and can misbehave on request (``idp.misbehave``): a wrong
``nonce``, ``aud`` or ``iss``, an expired ID token, ``access_denied``. Codes are single-use
and checked against the PKCE verifier, the client and the redirect URI, as a real one does.

``idp.shape`` makes its ID tokens Google's or Entra's, as their documentation shows them, and it
answers for Google's Cloud Identity API and Microsoft Graph too (``idp.groups_api``).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import secrets
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from tests.helpers.ports import free_port

CLIENT_ID = "hl-client"
CLIENT_SECRET = "hl-client-secret"
TENANT = "aaaabbbb-0000-cccc-1111-dddd2222eeee"
OID = "11111111-2222-3333-4444-555555555555"


@dataclass
class FakeUser:
    sub: str = "583231"
    login: str = "alice"
    name: str = "Alice"
    email: str = "alice@acme.example"
    email_verified: bool = True
    groups: list[str] = field(default_factory=lambda: ["fw-team"])  # oidc
    orgs: list[tuple[str, int]] = field(default_factory=lambda: [("acme", 100)])  # github
    teams: list[tuple[str, str, int]] = field(default_factory=lambda: [("acme", "fw", 200)])


def _b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


async def _form(request: Request) -> dict[str, str]:
    return dict(parse_qsl((await request.body()).decode()))


def _challenge(verifier: str) -> str:
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )


class FakeIdP:
    def __init__(self) -> None:
        self.user = FakeUser()
        self.misbehave: set[str] = set()  # wrong_nonce wrong_aud wrong_iss expired access_denied
        self.url = ""
        self.shape = "oidc"  # or google, entra
        self.claims: dict[str, Any] = {}  # added to the ID token; None leaves a claim out
        self.scope: str | None = None  # what the token endpoint says was granted
        # a groups API's answers: its method's name -> (status, body), or a list of them in turn
        self.groups_api: dict[str, Any] = {}
        self.asked: list[dict[str, Any]] = []  # the requests the groups APIs got
        self.codes: dict[str, dict[str, Any]] = {}
        self.tokens: dict[str, FakeUser] = {}
        self.used: set[str] = set()
        self.app = self._app()

    # ---------------------------------------------------------------- the app
    def _issue(self, request: Request, kind: str) -> RedirectResponse:
        q = request.query_params
        redirect = q.get("redirect_uri", "")
        state = q.get("state", "")
        if "access_denied" in self.misbehave:
            return RedirectResponse(
                redirect + "?" + urlencode({"error": "access_denied", "state": state}), 302
            )
        if q.get("client_id") != CLIENT_ID or q.get("code_challenge_method") != "S256":
            raise HTTPException(400, "bad authorize request")
        code = secrets.token_urlsafe(16)
        self.codes[code] = {
            "kind": kind,
            "redirect_uri": redirect,
            "challenge": q.get("code_challenge"),
            "nonce": q.get("nonce"),
            "user": self.user,
        }
        return RedirectResponse(redirect + "?" + urlencode({"code": code, "state": state}), 302)

    def _redeem(self, code: str, verifier: str, redirect_uri: str, client_id: str) -> dict:
        if code in self.used:
            raise HTTPException(400, "invalid_grant")  # used once
        grant = self.codes.pop(code, None)
        if grant is None or grant["redirect_uri"] != redirect_uri or client_id != CLIENT_ID:
            raise HTTPException(400, "invalid_grant")
        if _challenge(verifier) != grant["challenge"]:
            raise HTTPException(400, "invalid_grant")
        self.used.add(code)
        return grant

    def _app(self) -> FastAPI:
        app = FastAPI()

        @app.exception_handler(HTTPException)
        async def _err(_: Request, exc: HTTPException) -> JSONResponse:
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

        # -- OpenID Connect
        @app.get("/.well-known/openid-configuration")
        @app.get("/{tenant}/v2.0/.well-known/openid-configuration")
        def discovery(tenant: str | None = None) -> dict[str, Any]:
            return {
                "issuer": f"{self.url}/{tenant}/v2.0" if tenant else self.url,
                "authorization_endpoint": f"{self.url}/authorize",
                "token_endpoint": f"{self.url}/token",
                "userinfo_endpoint": f"{self.url}/userinfo",
            }

        @app.get("/authorize")
        def authorize(request: Request) -> RedirectResponse:
            return self._issue(request, "oidc")

        @app.post("/token")
        async def token(request: Request) -> dict[str, Any]:
            f = await _form(request)
            if (
                f.get("grant_type") != "authorization_code"
                or f.get("client_secret") != CLIENT_SECRET
            ):
                raise HTTPException(401, "invalid_client")
            grant = self._redeem(
                f.get("code", ""),
                f.get("code_verifier", ""),
                f.get("redirect_uri", ""),
                f.get("client_id", ""),
            )
            u: FakeUser = grant["user"]
            now = int(time.time())
            claims = {
                "iss": "https://evil.example" if "wrong_iss" in self.misbehave else self.url,
                "sub": u.sub,
                "aud": "someone-else" if "wrong_aud" in self.misbehave else CLIENT_ID,
                "exp": now - 10 if "expired" in self.misbehave else now + 300,
                "iat": now - 400 if "expired" in self.misbehave else now,
                "nonce": "not-yours" if "wrong_nonce" in self.misbehave else grant["nonce"],
                "preferred_username": u.login,
                "name": u.name,
                "email": u.email,
                "email_verified": u.email_verified,
            }
            if self.shape != "oidc":
                claims = self._shaped(claims, u)
            claims = {k: v for k, v in {**claims, **self.claims}.items() if v is not None}
            access = secrets.token_urlsafe(16)
            self.tokens[access] = u
            id_token = f"{_b64({'alg': 'RS256'})}.{_b64(claims)}.c2lnbmF0dXJl"
            out = {"access_token": access, "token_type": "Bearer", "id_token": id_token}
            return {**out, "scope": self.scope} if self.scope is not None else out

        def user_of(request: Request) -> FakeUser:
            auth = request.headers.get("authorization", "")
            u = self.tokens.get(auth.removeprefix("Bearer ").strip())
            if u is None:
                raise HTTPException(401, "bad token")
            return u

        @app.get("/userinfo")
        def userinfo(request: Request) -> dict[str, Any]:
            u = user_of(request)
            return {"sub": u.sub, "preferred_username": u.login, "groups": u.groups}

        # -- Google's Cloud Identity API and Microsoft Graph
        def groups_answer(method: str, request: Request, body: Any) -> Response:
            user_of(request)
            self.asked.append({"method": method, "query": dict(request.query_params), "body": body})
            answer = self.groups_api.get(method, (403, {"error": {"code": 403}}))
            if isinstance(answer, list):
                answer = answer.pop(0)
            status, content = answer
            if status == 302:
                return RedirectResponse(content, 302)
            return JSONResponse(content, status_code=status)

        @app.get("/v1/groups/-/memberships:{method}")
        def google_groups(method: str, request: Request) -> Response:
            return groups_answer(method, request, None)

        @app.post("/v1.0/me/{method}")
        async def graph(method: str, request: Request) -> Response:
            return groups_answer(method, request, await request.json())

        # -- GitHub-shaped OAuth
        @app.get("/login/oauth/authorize")
        def gh_authorize(request: Request) -> RedirectResponse:
            return self._issue(request, "github")

        @app.post("/login/oauth/access_token")
        async def gh_token(request: Request) -> dict[str, Any]:
            f = await _form(request)
            if f.get("client_secret") != CLIENT_SECRET:
                return {"error": "incorrect_client_credentials"}
            try:
                grant = self._redeem(
                    f.get("code", ""),
                    f.get("code_verifier", ""),
                    f.get("redirect_uri", ""),
                    f.get("client_id", ""),
                )
            except HTTPException:
                return {"error": "bad_verification_code"}  # GitHub answers 200
            access = "gho_" + secrets.token_urlsafe(16)
            self.tokens[access] = grant["user"]
            return {"access_token": access, "token_type": "bearer", "scope": "read:user,read:org"}

        @app.get("/user")
        def gh_user(request: Request) -> dict[str, Any]:
            u = user_of(request)
            return {"id": int(u.sub), "login": u.login, "name": u.name, "email": u.email}

        @app.get("/user/orgs")
        def gh_orgs(request: Request) -> list[dict[str, Any]]:
            return [{"login": o, "id": i} for o, i in user_of(request).orgs]

        @app.get("/user/teams")
        def gh_teams(request: Request) -> list[dict[str, Any]]:
            return [
                {"id": i, "slug": s, "organization": {"login": o}}
                for o, s, i in user_of(request).teams
            ]

        return app

    def _shaped(self, claims: dict[str, Any], u: FakeUser) -> dict[str, Any]:
        """An ID token's claims as Google or Entra (v2.0) documents them, from the plain ones."""
        base = {k: claims[k] for k in ("iss", "aud", "exp", "iat", "nonce", "name")}
        if self.shape == "google":
            # developers.google.com/identity/openid-connect/openid-connect, "An ID token's payload"
            return {
                **base,
                "azp": CLIENT_ID,
                "sub": u.sub,
                "at_hash": "HK6E_P6Dh8Y93mRNtsDB1Q",
                "hd": u.email.rsplit("@", 1)[1],
                "email": u.email,
                "email_verified": u.email_verified,
            }
        # learn.microsoft.com/en-us/entra/identity-platform/id-token-claims-reference
        if claims["iss"] == self.url:
            base["iss"] = f"{self.url}/{TENANT}/v2.0"
        return {
            **base,
            "ver": "2.0",
            "nbf": claims["iat"],
            "sub": "OLu859SGc2Sr9ZsqbkG-QbeLgJlb41KcdiPoLYNpSFA",  # pairwise
            "oid": OID,
            "tid": TENANT,
            "preferred_username": u.email,
            "aio": "opaque",
        }

    # ---------------------------------------------------------------- a browser's part
    def approve(self, authorize_url: str) -> str:
        """What the browser does at the provider: the URL it's sent back to."""
        r = httpx.get(authorize_url, follow_redirects=False, timeout=5)
        assert r.status_code == 302, r.text
        return r.headers["location"]


@contextlib.contextmanager
def fake_idp() -> Iterator[FakeIdP]:
    """A FakeIdP serving on 127.0.0.1 in a thread, for the block's duration."""
    idp = FakeIdP()
    port = free_port()
    idp.url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(
        uvicorn.Config(idp.app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    )
    t = threading.Thread(target=server.run, name="fake-idp", daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "the fake IdP didn't start"
    try:
        yield idp
    finally:
        server.should_exit = True
        t.join(timeout=10)
