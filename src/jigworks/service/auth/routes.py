"""Login, logout, sessions and the device flow (decision 0016, section 3).

Only on the TCP listener, and only with ``auth:`` in the config. Redirect URIs come from
``auth.public_url``, never from the request. Every response here is ``no-store`` and sends no
referrer to another site. The browser pages are minimal server-rendered HTML.
"""

from __future__ import annotations

import html
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.routing import APIRoute

from jigworks import audit
from jigworks.audit import AuditUnavailable, Subject
from jigworks.principal import Principal, from_token
from jigworks.service.auth import oidc
from jigworks.service.auth import sessions as sessions_mod
from jigworks.service.auth.sessions import (
    COOKIE,
    DEVICE_TTL_S,
    LOGIN_COOKIE,
    LOGIN_TTL_S,
    SESSION_PREFIX,
    SessionTable,
    iso_at,
    require_fresh,
    session_json,
)

log = logging.getLogger("jigworks.service.auth")

# same-origin, not no-referrer: under no-referrer a browser sends "Origin: null" with the
# approval page's own form, and the Origin check refuses it
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "same-origin"}


class _AuthRoute(APIRoute):
    """Adds ``no-store`` and ``same-origin`` referrers to every response, errors included."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def wrapped(request: Request) -> Response:
            try:
                resp = await handler(request)
            except HTTPException as e:
                resp = JSONResponse({"error": e.detail}, status_code=e.status_code)
            except AuditUnavailable as e:
                resp = JSONResponse({"error": f"audit_unavailable: {e}"}, status_code=503)
            resp.headers.update(NO_STORE)
            return resp

        return wrapped


def safe_next(value: str | None) -> str:
    """A local path to go to after login; anything else becomes ``/`` (no open redirect)."""
    if not value or not value.startswith("/") or value.startswith(("//", "/\\")):
        return "/"
    if any(ord(ch) < 0x21 or ch in "\\\x7f" for ch in value):
        return "/"
    u = urlsplit(value)
    if u.scheme or u.netloc:
        return "/"
    return value


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width'>"
        f"<title>{html.escape(title)} · Jigworks</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:36rem;margin:3rem auto;"
        "padding:0 1rem}code{font-size:1.4rem}button{font-size:1rem;margin-right:.5rem}</style>"
        f"</head><body><h1>{html.escape(title)}</h1>{body}</body></html>"
    )
    return HTMLResponse(doc, status_code=status, headers={"X-Frame-Options": "DENY"})


def _cookie(resp: Response, name: str, value: str, max_age: int) -> None:
    resp.set_cookie(
        name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax"
    )


def _forget(resp: Response, name: str) -> None:
    resp.set_cookie(name, "", max_age=0, path="/", secure=True, httponly=True, samesite="lax")


def _unrecorded(what: str, e: AuditUnavailable) -> str:
    """A revocation that went ahead without its audit event: taking access away matters more
    than the record (as ``jigworks token revoke``), but the caller hears (503) it wasn't
    recorded. Logged as a warning; the error message is returned."""
    log.warning("revoked %s, but the revocation isn't in the audit log: %s", what, e)
    return f"audit_unavailable: revoked {what}, but the revocation isn't in the audit log: {e}"


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    config = getattr(daemon, "config", None)
    if not tcp or config is None or config.auth is None:
        return APIRouter()
    r = APIRouter(route_class=_AuthRoute)
    manage = Depends(need("sessions.manage"))
    providers: dict[str, tuple[Any, oidc.IdentityProvider]] = {}

    def store() -> SessionTable:
        s = getattr(daemon, "sessions", None)
        if s is None:
            raise HTTPException(404, "login isn't configured")
        return s

    def auth() -> Any:
        a = daemon.config.auth
        if a is None:
            raise HTTPException(404, "login isn't configured")
        return a

    def provider(name: str) -> oidc.IdentityProvider:
        cfg = next((p for p in auth().providers if p.name == name), None)
        if cfg is None:
            raise HTTPException(404, f"no login provider {name!r}")
        have = providers.get(name)
        if have is None or have[0] is not cfg:  # the config changed: start afresh
            have = (cfg, oidc.provider(cfg))
            providers[name] = have
        return have[1]

    def public() -> str:
        return auth().public_url.rstrip("/")

    def redirect_uri(name: str) -> str:
        return f"{public()}/auth/callback/{name}"

    def client_of(request: Request) -> tuple[str, str]:
        addr = request.client.host if request.client else ""
        return addr, (request.headers.get("user-agent") or "")[:200]

    def failed(request: Request, provider_name: str, reason: str, who: Principal | None = None):
        addr, _ = client_of(request)
        log.warning("login through %s refused (%s) from %s", provider_name, reason, addr)
        audit.emit(
            "auth.login_failed",
            actor=who or audit.SYSTEM,
            outcome="refused",
            provider=provider_name,
            reason=reason,
            client_addr=addr,
        )

    def person_of(ident: oidc.Identity) -> Principal:
        return Principal(
            kind="person",
            id=f"{ident.provider}:id/{ident.subject}",
            name=f"{ident.provider}:{ident.login}",
            provider=ident.provider,
            login=ident.login,
            subject=ident.subject,
        )

    def caller(request: Request) -> tuple[Principal | None, dict[str, Any] | None]:
        """Whoever sent this: a session (bearer or cookie, with its row) or a token. An
        ``Authorization: Bearer`` header with nothing after it is a 401, never the cookie."""
        header = request.headers.get("authorization", "")
        bearer = header.removeprefix("Bearer ").strip() if header.startswith("Bearer ") else ""
        if header.startswith("Bearer ") and not bearer:
            raise HTTPException(401, "an empty bearer: send a token or a session after Bearer")
        if bearer.startswith(SESSION_PREFIX) or (not bearer and request.cookies.get(COOKIE)):
            row = store().row_for(request, bearer or None)
            return (store().principal(row), row) if row is not None else (None, None)
        if bearer:
            from jigworks.api.tokens import TokenRegistry

            entry = TokenRegistry(daemon.home.tokens).check(bearer)
            return (from_token(entry), None) if entry is not None else (None, None)
        return None, None

    # -------------------------------------------------------------- web login
    @r.get("/", response_model=None)
    def home(request: Request) -> Response:
        """Where a login with no ``next`` lands: who you are, or a link to log in."""
        row = store().row_for(request, None)  # a browser's cookie, never a bearer
        if row is None or row["kind"] != "web":
            return _page("Jigworks", "<p><a href='/auth/login'>Log in</a></p>")
        me = store().principal(row)
        return _page(
            "Jigworks",
            f"<p>Logged in as <b>{html.escape(me.name)}</b>"
            f" ({html.escape(', '.join(me.roles) or 'no roles')}).</p>"
            "<p>To log in a command line, run <code>jigworks login --url "
            f"{html.escape(public())}</code> and open the address it shows.</p>",
        )

    @r.get("/auth/login", response_model=None)
    def login(
        request: Request,
        provider_name: str | None = Query(None, alias="provider"),
        next: str | None = None,
    ) -> Response:
        """Start a web login: redirects to the provider. ``next`` must be a local path."""
        target = safe_next(next)
        names = [p.name for p in auth().providers]
        if provider_name is None and len(names) != 1:
            links = "".join(
                f"<li><a href='/auth/login?provider={quote(n)}&amp;next={quote(target)}'>"
                f"{html.escape(n)}</a></li>"
                for n in names
            )
            return _page("Log in", f"<p>Log in with:</p><ul>{links}</ul>")
        p = provider(provider_name or names[0])
        state, verifier, nonce, binding = store().start_login(p.name, target)
        try:
            url = p.authorize_url(redirect_uri(p.name), state, oidc.pkce_challenge(verifier), nonce)
        except oidc.LoginError as e:
            store().logins.pop(state, None)
            failed(request, p.name, e.reason)
            return _page("Login unavailable", f"<p>{html.escape(str(e))}</p>", 502)
        resp = RedirectResponse(url, status_code=302)
        _cookie(resp, LOGIN_COOKIE, binding, int(LOGIN_TTL_S))
        return resp

    @r.get("/auth/callback/{provider_name}", response_model=None)
    def callback(
        request: Request,
        provider_name: str,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
    ) -> Response:
        """Where the provider sends the browser back: checks the state, exchanges the code,
        checks the allow-list, starts a session and goes to the login's ``next``."""
        p = provider(provider_name)
        pending = store().take_login(state or "", request.cookies.get(LOGIN_COOKIE), p.name)

        def refuse(reason: str, message: str, who: Principal | None = None) -> Response:
            failed(request, p.name, reason, who)
            resp = _page("Login failed", f"<p>{html.escape(message)}</p>", 403)
            _forget(resp, LOGIN_COOKIE)
            return resp

        if pending is None:
            return refuse("bad_state", "This login expired or was already used. Start again.")
        if error or not code:
            reason = re.sub(r"[^a-z_]", "", (error or "no_code").lower())[:40] or "no_code"
            return refuse(f"provider:{reason}", "The provider didn't log you in.")
        try:
            ident = p.exchange(code, redirect_uri(p.name), pending.verifier, pending.nonce)
        except oidc.LoginError as e:
            return refuse(e.reason, "The provider's answer didn't check out. Start again.")
        if not oidc.identity_allowed(ident, p.config, getattr(daemon, "home", None)):
            return refuse(
                "not_allowed",
                f"{ident.login} may not log in here through {p.name}.",
                person_of(ident),
            )
        addr, agent = client_of(request)
        secret, row = store().create(ident, kind="web", client_addr=addr, client_agent=agent)
        who = store().principal(row)
        audit.emit(
            "auth.login",
            actor=who,
            subject=Subject("session", row["id"]),
            provider=p.name,
            via="web",
            client_addr=addr,
        )
        log.info("%s logged in through %s (session %s)", who.name, p.name, row["id"])
        resp = RedirectResponse(pending.next, status_code=302)
        _forget(resp, LOGIN_COOKIE)
        _cookie(resp, COOKIE, secret, int(row["expires_at"] - row["created_at"]))
        return resp

    # -------------------------------------------------------------- the caller's session
    @r.post("/auth/logout")
    def logout(request: Request, all_: bool = Query(False, alias="all")) -> JSONResponse:
        """End this session; ``?all=1`` ends every session of this person."""
        who, row = caller(request)
        if who is None or row is None:
            raise HTTPException(401, "not logged in")
        # the session came from the bearer only if one was sent (caller() refuses an empty one)
        via_bearer = request.headers.get("authorization", "").startswith("Bearer ")
        why = store().check_csrf(request, who, via_bearer=via_bearer)
        if why:
            raise HTTPException(403, why)
        unaudited: AuditUnavailable | None = None
        if all_:
            try:
                audit.emit(
                    "auth.session_revoked",
                    actor=who,
                    subject=Subject("person", who.id),
                    scope="all",
                )
            except AuditUnavailable as e:
                unaudited = e
            n = store().revoke_person(row["provider"], row["subject"])
        else:
            n = int(store().revoke(row["id"]))
        if unaudited is not None:
            resp = JSONResponse(
                {"error": _unrecorded(f"{n} sessions of {who.name}", unaudited), "revoked": n},
                status_code=503,
            )
        else:
            audit.emit("auth.logout", actor=who, subject=Subject("session", row["id"]), all=all_)
            resp = JSONResponse({"ok": True, "revoked": n})
        _forget(resp, COOKIE)
        return resp

    @r.get("/auth/session")
    def session(request: Request) -> dict[str, Any]:
        """Who the caller is: a person's session (with its CSRF value) or a token."""
        who, row = caller(request)
        if who is None:
            raise HTTPException(401, "not logged in")
        out: dict[str, Any] = {
            "kind": who.kind,
            "id": who.id,
            "name": who.name,
            "scopes": sorted(who.scopes),
            "labs": list(who.labs) if who.labs is not None else None,
            "projects": list(who.projects) if who.projects is not None else None,
            "roles": list(who.roles),
        }
        if row is not None:
            out.update(
                provider=who.provider,
                login=who.login,
                groups=sorted(n for n, _ in who.groups),
                session_id=row["id"],
                session_kind=row["kind"],
                authenticated_at=iso_at(row["authenticated_at"]),
                expires_at=iso_at(row["expires_at"]),
                csrf=row["csrf"],
            )
        return out

    # -------------------------------------------------------------- the device flow
    def _not_web() -> Response:
        # a command line's session can't approve another: it would renew itself for ever
        return _page(
            "Refused",
            "<p>Only a browser login can approve a command line. Log in at "
            "<a href='/auth/login'>/auth/login</a>.</p>",
            403,
        )

    def device_page(request: Request, code: str | None) -> Response:
        row = store().row_for(request, None)  # a browser's cookie, never a bearer
        if row is not None and row["kind"] != "web":
            return _not_web()
        if row is None:
            back = "/auth/device" + (f"?code={quote(code)}" if code else "")
            return RedirectResponse(f"/auth/login?next={quote(back, safe='')}", status_code=302)
        me = store().principal(row)
        d = store().device_by_user_code(code) if code else None
        if d is None or d.status != "pending":
            note = "<p>That code isn't valid any more.</p>" if code else ""
            return _page(
                "Log in a command line",
                f"{note}<p>Logged in as {html.escape(me.name)}.</p>"
                "<form method='get' action='/auth/device'>"
                "<label>Code shown by <code>jigworks login</code>: "
                "<input name='code' autocomplete='off' autofocus></label> "
                "<button>Continue</button></form>",
                200 if not code else 400,
            )
        csrf = html.escape(row["csrf"])
        uc = html.escape(d.user_code)
        return _page(
            "Log in a command line",
            f"<p>A command line asks to act as <b>{html.escape(me.name)}</b>.</p>"
            f"<p>Code: <code>{uc}</code></p>"
            f"<p>From: {html.escape(d.client_addr)}<br>Client: {html.escape(d.client_agent)}</p>"
            "<p>Approve only if you just ran <code>jigworks login</code> and see the same code.</p>"
            "<form method='post' action='/auth/device'>"
            f"<input type='hidden' name='user_code' value='{uc}'>"
            f"<input type='hidden' name='csrf' value='{csrf}'>"
            "<button name='decision' value='approve'>Approve</button>"
            "<button name='decision' value='deny'>Deny</button></form>",
        )

    @r.get("/auth/device", response_model=None)
    def device_get(request: Request, code: str | None = None) -> Response:
        """The page where a person approves a CLI's login (logs them in first)."""
        return device_page(request, code)

    @r.post("/auth/device", response_model=None)
    async def device_post(request: Request) -> Response:
        """A CLI starts a device login (JSON: ``client``), or the approval page's form."""
        ctype = request.headers.get("content-type", "")
        if ctype.startswith("application/x-www-form-urlencoded"):
            form = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
            return device_decide(
                request,
                form.get("user_code", ""),
                form.get("csrf", ""),
                form.get("decision", ""),
            )
        try:
            body = await request.json() if await request.body() else {}
        except ValueError:
            body = {}
        client = body.get("client") if isinstance(body, dict) else None
        device_code, d = store().start_device(request, str(client) if client else None)
        uri = f"{public()}/auth/device"
        return JSONResponse(
            {
                "device_code": device_code,
                "user_code": d.user_code,
                "verification_uri": uri,
                "verification_uri_complete": f"{uri}?code={d.user_code}",
                "expires_in": int(DEVICE_TTL_S),
                "interval": d.interval,
            }
        )

    def device_decide(request: Request, user_code: str, csrf: str, decision: str) -> Response:
        row = store().row_for(request, None)
        if row is None:
            return _page("Not logged in", "<p>Log in first.</p>", 401)
        if row["kind"] != "web":
            return _not_web()
        if request.headers.get("origin", "") != oidc.origin(public()):
            return _page("Refused", "<p>Cross-site request refused.</p>", 403)
        if not csrf or not secrets.compare_digest(csrf, row["csrf"]):
            return _page("Refused", "<p>Cross-site request refused.</p>", 403)
        d = store().device_by_user_code(user_code)
        if d is None or d.status != "pending":
            return _page("Code not valid", "<p>That code isn't valid any more.</p>", 400)
        me = store().principal(row)
        if decision != "approve":
            d.status = "denied"
            return _page("Denied", "<p>The command line won't be logged in.</p>")
        d.status, d.approved_by = "approved", row
        audit.emit(
            "auth.device_approved",
            actor=me,
            subject=Subject("person", me.id),
            client_addr=d.client_addr,
            client_agent=d.client_agent,
        )
        return _page("Approved", "<p>You can close this page and go back to the terminal.</p>")

    @r.post("/auth/device/token")
    async def device_token(request: Request) -> JSONResponse:
        """The CLI's poll: ``authorization_pending``, ``slow_down``, ``access_denied``,
        ``expired_token``, or its session (shown once)."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        code = body.get("device_code") if isinstance(body, dict) else None
        found = store().device(str(code or ""))
        if found is None:
            raise HTTPException(400, "expired_token")
        key, d = found
        t = sessions_mod.now()  # the module's, so tests can freeze it
        if t - d.created > DEVICE_TTL_S:
            store().devices.pop(key, None)
            raise HTTPException(400, "expired_token")
        if d.status == "denied":
            store().devices.pop(key, None)
            raise HTTPException(400, "access_denied")
        if d.status == "pending":
            too_soon = d.last_poll and t - d.last_poll < d.interval - 0.5
            d.last_poll = t
            if too_soon:
                d.interval += 5
                raise HTTPException(400, "slow_down")
            raise HTTPException(400, "authorization_pending")
        store().devices.pop(key, None)  # used once
        approver = d.approved_by or {}
        live = store().get(str(approver.get("id")))
        if live is None or live["kind"] != "web" or store().refusal(live, t) is not None:
            raise HTTPException(400, "access_denied")
        groups = store().principal(live).groups
        ident = oidc.Identity(
            provider=live["provider"],
            subject=live["subject"],
            login=live["login"],
            name=live["name"],
            email=live["email"],
            email_verified=bool(live["email_verified"]),
            groups=groups,
        )
        secret, row = store().create(
            ident,
            kind="cli",
            client_addr=d.client_addr,
            client_agent=d.client_agent,
            authenticated_at=live["authenticated_at"],  # not now: no fresher than the login
            expires_by=live["expires_at"],  # never outlives the session that approved it
        )
        who = store().principal(row)
        audit.emit(
            "auth.login",
            actor=who,
            subject=Subject("session", row["id"]),
            provider=live["provider"],
            via="cli",
            client_addr=d.client_addr,
        )
        log.info("%s logged in a command line (session %s)", who.name, row["id"])
        return JSONResponse(
            {
                "session": secret,
                "person": who.name,
                "expires_at": iso_at(row["expires_at"]),
                "expires_in": int(row["expires_at"] - t),
            }
        )

    # -------------------------------------------------------------- admins
    @r.get("/auth/sessions")
    def sessions_list(
        person: str | None = None,
        who: Principal = manage,
    ) -> list[dict[str, Any]]:
        """Everyone's live sessions (never their secrets). ``person``: ``<provider>:<login>``."""
        require_fresh(who, "sessions.manage", daemon.config)
        rows = store().list()
        out = [session_json(x) for x in rows]
        return [s for s in out if person is None or s["person"] == person]

    @r.delete("/auth/sessions/{session_id}")
    def sessions_revoke(
        session_id: str,
        who: Principal = manage,
    ) -> dict[str, Any]:
        """Revoke a session; it stops working on its next request."""
        require_fresh(who, "sessions.manage", daemon.config)
        row = store().get(session_id)
        if row is None or row["revoked_at"] is not None:
            raise HTTPException(404, f"no live session {session_id}")
        unaudited: AuditUnavailable | None = None
        try:
            audit.emit(
                "auth.session_revoked",
                actor=who,
                subject=Subject("session", session_id),
                person=f"{row['provider']}:{row['login']}",
            )
        except AuditUnavailable as e:
            unaudited = e
        store().revoke(session_id)
        if unaudited is not None:
            raise HTTPException(503, _unrecorded(f"session {session_id}", unaudited))
        return {"ok": True}

    return r
