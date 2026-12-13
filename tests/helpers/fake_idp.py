"""A fake login provider for tests: OpenID Connect and GitHub-shaped OAuth on 127.0.0.1.

It auto-approves ``idp.user`` and can misbehave on request (``idp.misbehave``): a wrong
``nonce``, ``aud`` or ``iss``, an expired ID token, ``access_denied``. Codes are single-use
and checked against the PKCE verifier, the client and the redirect URI, as a real one does.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

CLIENT_ID = "jw-client"
CLIENT_SECRET = "jw-client-secret"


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
        def discovery() -> dict[str, Any]:
            return {
                "issuer": self.url,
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
            access = secrets.token_urlsafe(16)
            self.tokens[access] = u
            id_token = f"{_b64({'alg': 'RS256'})}.{_b64(claims)}.c2lnbmF0dXJl"
            return {"access_token": access, "token_type": "Bearer", "id_token": id_token}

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

    # ---------------------------------------------------------------- a browser's part
    def approve(self, authorize_url: str) -> str:
        """What the browser does at the provider: the URL it's sent back to."""
        r = httpx.get(authorize_url, follow_redirects=False, timeout=5)
        assert r.status_code == 302, r.text
        return r.headers["location"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def fake_idp() -> Iterator[FakeIdP]:
    """A FakeIdP serving on 127.0.0.1 in a thread, for the block's duration."""
    idp = FakeIdP()
    port = _free_port()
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
