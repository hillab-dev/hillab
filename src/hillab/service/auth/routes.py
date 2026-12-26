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
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.routing import APIRoute

from hillab import audit, policy
from hillab.audit import AuditUnavailable, Subject
from hillab.home import auth_days
from hillab.principal import Principal, from_token
from hillab.service.auth import invites, oidc, people
from hillab.service.auth import sessions as sessions_mod
from hillab.service.auth.access import AccessError, AccessFile, Invite
from hillab.service.auth.sessions import (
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
from hillab.util.text import esc

log = logging.getLogger("hillab.service.auth")

# same-origin, not no-referrer: under no-referrer a browser sends "Origin: null" with the
# approval page's own form, and the Origin check refuses it
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "same-origin"}


# the access file is broken (SessionTable.access): nobody's rights are guessed
UNREADABLE = (
    "<p>The coordinator can't read who has access, so nobody can log in until that's fixed. Tell"
    " the person who runs it: its log says what's wrong.</p>"
)


class _AuthRoute(APIRoute):
    """Adds ``no-store`` and ``same-origin`` referrers to every response, errors included."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def wrapped(request: Request) -> Response:
            try:
                resp = await handler(request)
            except HTTPException as e:
                if e.status_code == 503 and "text/html" in request.headers.get("accept", ""):
                    resp = _page("Can't log in now", UNREADABLE, 503)
                else:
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


# Floor tape, as the dashboard: its tokens, fonts, logo and styles, served under /auth/static so
# the login pages look the same with the dashboard off. Everything from this origin.
STATIC = Path(__file__).parent / "static"
PAGE_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'"
)


@cache
def _template() -> Any:
    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(
        loader=FileSystemLoader(Path(__file__).parent / "templates"),
        autoescape=select_autoescape(["html", "j2"]),
    )
    return env.get_template("page.html.j2")


def _page(title: str, body: str, status: int = 200, *, home: str = "/") -> HTMLResponse:
    """A login page: ``body`` is HTML the caller built, with every value escaped."""
    from markupsafe import Markup

    doc = _template().render(title=title, body=Markup(body), home=home)
    headers = {
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": PAGE_CSP,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "same-origin",
    }
    return HTMLResponse(doc, status_code=status, headers=headers)


KIND_NAMES = {
    "github": "GitHub",
    "google": "Google",
    "entra": "Microsoft Entra ID",
    "oidc": "OpenID Connect",
}

# What each role lets a person do, for someone who has never seen HIL Lab (docs/identity.md)
ROLE_CAN = {
    "viewer": "See the project's runs, results and logs.",
    "developer": "See the project's runs, results and logs, start runs, and lease stations.",
    "maintainer": "Do all a developer can, manage the project's secrets, and give people the"
    " viewer and developer roles. If the project allows it, approve forks' commits, and publish a"
    " run as passed when only the lab failed.",
    "lab-admin": "Lease the lab's stations, take them out of service and put them back, and"
    " see the jobs that ran on them and run those again.",
}


def _named(name: str, kind: str) -> tuple[str, str]:
    """A provider for people: its name, and its kind if that adds anything."""
    kind_name = KIND_NAMES.get(kind, kind)
    return (kind_name, "") if name == kind else (name, kind_name)


def _why_failed(reason: str, provider: str) -> str:
    """A login the provider's answer ruined, in words (``provider`` is escaped already), with
    the reason's code for whoever runs the coordinator: it's in the log too."""
    code = f" <code>{html.escape(reason)}</code></p>"
    tell = (
        "<p class='muted small'>If it keeps happening, give this code to the person who runs the"
        " coordinator:" + code
    )
    if reason == "provider:access_denied":
        return f"<p>{provider} says the login was cancelled or refused.</p>"
    if reason in ("wrong_issuer", "wrong_audience", "bad_discovery", "bad_userinfo"):
        return (
            f"<p>The coordinator and {provider} aren't set up to work together, so trying again"
            " probably won't help. Give this code to the person who runs the coordinator:" + code
        )
    if reason == "provider_unreachable":
        return (
            f"<p>The coordinator couldn't reach {provider} to check your login. Wait a minute,"
            " then try again.</p>" + tell
        )
    if reason in ("expired_id_token", "wrong_nonce", "code_rejected"):
        return f"<p>{provider}'s answer was too old or was for another login.</p>" + tell
    return f"<p>{provider} answered with an error. Wait a minute, then try again.</p>" + tell


CROSS_SITE = "<p>This request came from another site, so it was refused. Nothing changed.</p>"


class InviteRefused(Exception):
    """An invitation that can't be used now: the page that says so (``body`` is HTML, with
    every value escaped) and ``reason``, a code for the audit log."""

    def __init__(self, reason: str, title: str, body: str, status: int):
        super().__init__(reason)
        self.reason, self.title, self.body, self.status = reason, title, body, status


def has_role(who: Principal, invite: Invite) -> bool:
    """Can they already do what the invitation would let them?"""
    if policy.is_admin(who):
        return True
    if invite.lab is not None:
        return invite.lab in policy.admin_labs(who)
    return policy.project_level(who, invite.project) >= policy.LEVELS[invite.role]


def _roles_text(names: tuple[str, ...]) -> str:
    """``maintainer:fw`` as "maintainer of fw"."""
    return ", ".join(r.replace(":", " of ", 1) for r in names)


async def _form(request: Request) -> dict[str, str]:
    """A page's own form post."""
    return dict(parse_qsl((await request.body()).decode("utf-8", "replace")))


def _cookie(resp: Response, name: str, value: str, max_age: int) -> None:
    resp.set_cookie(
        name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax"
    )


def _forget(resp: Response, name: str) -> None:
    resp.set_cookie(name, "", max_age=0, path="/", secure=True, httponly=True, samesite="lax")


def _unrecorded(what: str, e: AuditUnavailable) -> str:
    """A revocation that went ahead without its audit event: taking access away matters more
    than the record (as ``hillab token revoke``), but the caller hears (503) it wasn't
    recorded. Logged as a warning; the error message is returned."""
    log.warning("revoked %s, but the revocation isn't in the audit log: %s", esc(what), e)
    return f"audit_unavailable: revoked {what}, but the revocation isn't in the audit log: {e}"


def router(daemon: Any, need: Callable[[str], Callable[..., Any]], *, tcp: bool) -> APIRouter:
    """The routes; ``need(action)`` is the dependency every route declares its action with."""
    config = getattr(daemon, "config", None)
    if not tcp or config is None or config.auth is None:
        return APIRouter()
    r = APIRouter(route_class=_AuthRoute)
    manage = Depends(need("sessions.manage"))
    posted = Depends(_form)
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
        log.warning("login through %s refused (%s) from %s", esc(provider_name), reason, addr)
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
            from hillab.api.tokens import TokenRegistry
            from hillab.service.auth import standing

            if (p := standing.identify(store(), bearer, [])) is not None:
                return p, None
            entry = TokenRegistry(daemon.home.tokens).check(bearer)
            return (from_token(entry), None) if entry is not None else (None, None)
        return None, None

    def dashboard_on() -> bool:
        from hillab import plugins

        config = getattr(daemon, "config", None)
        return config is not None and any(p.name == "dashboard" for p in plugins.active(config))

    def page(title: str, body: str, status: int = 200) -> HTMLResponse:
        return _page(title, body, status, home="/ui" if dashboard_on() else "/")

    def try_again(next_: str = "/", *, invited: bool = False) -> str:
        if invited:  # the coordinator no longer has the link: only the person does
            return "<p>The invitation still works: open its link again.</p>"
        return (
            "<p class='actions'><a class='btn' href='/auth/login?next="
            f"{html.escape(quote(next_, safe=''))}'>Try again</a></p>"
        )

    @r.get("/auth/static/{path:path}", include_in_schema=False)
    def static(path: str) -> Response:
        """The login pages' files: their own styles, then the dashboard's (which they build
        on), then DESIGN.md's tokens, fonts and logo."""
        from hillab.integrations.dashboard.routes import DESIGN, static_file
        from hillab.integrations.dashboard.routes import STATIC as DASHBOARD

        return static_file(path, STATIC, DASHBOARD, DESIGN)

    # -------------------------------------------------------------- web login
    @r.get("/", response_model=None)
    def home(request: Request) -> Response:
        """Where a login with no ``next`` lands: who you are, or a link to log in."""
        row = store().row_for(request, None)  # a browser's cookie, never a bearer
        if row is None or row["kind"] != "web":
            return page(
                "Log in",
                "<p>Log in to see the lab's boards, runs and results. What you can see and do"
                " depends on your role.</p>"
                "<p class='actions'><a class='btn' href='/auth/login'>Log in</a></p>",
            )
        me = store().principal(row)
        roles = _roles_text(me.roles)
        dashboard = (
            "<p class='actions'><a class='btn' href='/ui'>Open the dashboard</a></p>"
            if dashboard_on()
            else ""
        )
        return page(
            "You're logged in",
            f"<p>You're <b>{html.escape(me.name)}</b>. "
            + (
                f"Your role: {html.escape(roles)}."
                if len(me.roles) == 1
                else f"Your roles: {html.escape(roles)}."
                if roles
                else "You don't have a role yet, so there's nothing for you to see. Ask an"
                " admin to give you one."
            )
            + "</p>"
            + dashboard
            + "<p>To use <code>hil</code> in a terminal as well, run this and open the address it"
            " shows:</p>"
            f"<code class='command'>hil login --url {html.escape(public())}</code>",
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
        if provider_name is not None and provider_name not in names:
            return page(
                "No such login",
                f"<p>This coordinator has no login called <b>{html.escape(provider_name)}</b>."
                " The link may be old.</p>" + try_again(target),
                404,
            )
        if provider_name is None and len(names) != 1:
            links = "".join(
                f"<li><a class='btn btn-secondary' href='/auth/login?provider={quote(p.name)}"
                f"&amp;next={quote(target, safe='')}'>{provider_label(p)}</a></li>"
                for p in auth().providers
            )
            return page(
                "Log in",
                f"<p>Choose the account to log in with.</p><ul class='providers'>{links}</ul>",
            )
        started = begin(request, provider(provider_name or names[0]), target)
        if isinstance(started, HTMLResponse):
            return started
        url, binding = started
        resp = RedirectResponse(url, status_code=302)
        _cookie(resp, LOGIN_COOKIE, binding, int(LOGIN_TTL_S))
        return resp

    def provider_label(p: Any) -> str:
        name, kind = _named(p.name, str(p.kind or ""))
        return html.escape(name) + (
            f"<span class='kind'>{html.escape(kind)}</span>" if kind else ""
        )

    def begin(
        request: Request, p: oidc.IdentityProvider, target: str, invite: str | None = None
    ) -> tuple[str, str] | HTMLResponse:
        """A pending login: the provider's address to go to and the login cookie's value; or
        the page that says why not. ``invite``: the hash of the invitation it's to accept."""
        state, verifier, nonce, binding = store().start_login(p.name, target, invite=invite)
        try:
            url = p.authorize_url(redirect_uri(p.name), state, oidc.pkce_challenge(verifier), nonce)
        except oidc.LoginError as e:
            store().logins.pop(state, None)
            failed(request, p.name, e.reason)
            return page(
                "Can't log in now",
                _why_failed(e.reason, html.escape(_named(p.name, str(p.config.kind or ""))[0]))
                + try_again(target, invited=invite is not None),
                502,
            )
        return url, binding

    @r.get("/auth/callback/{provider_name}", response_model=None)
    def callback(
        request: Request,
        provider_name: str,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
    ) -> Response:
        """Where the provider sends the browser back: checks the state, exchanges the code,
        checks the allow-list (or accepts the invitation the login came with), starts a session
        and goes to the login's ``next``."""
        p = provider(provider_name)
        pending = store().take_login(state or "", request.cookies.get(LOGIN_COOKIE), p.name)

        invited = pending is not None and pending.invite is not None

        def refuse(
            reason: str,
            body: str,
            who: Principal | None = None,
            *,
            title: str = "You're not logged in",
            status: int = 403,
        ) -> Response:
            """``body``: HTML, with every value escaped."""
            failed(request, p.name, reason, who)
            resp = page(title, body, status)
            _forget(resp, LOGIN_COOKIE)
            return resp

        at = html.escape(_named(p.name, str(p.config.kind or ""))[0])
        if pending is None:
            return refuse(
                "bad_state",
                "<p>This login took too long, was already used, or began in another browser."
                " Start again. If someone sent you an invitation, open its link again.</p>"
                + try_again(),
            )
        if error or not code:
            reason = re.sub(r"[^a-z_]", "", (error or "no_code").lower())[:40] or "no_code"
            reason = f"provider:{reason}"
            return refuse(
                reason,
                _why_failed(reason, at) + try_again(pending.next, invited=invited),
            )
        try:
            ident = p.exchange(code, redirect_uri(p.name), pending.verifier, pending.nonce)
        except oidc.LoginError as e:
            return refuse(
                e.reason,
                _why_failed(e.reason, at) + try_again(pending.next, invited=invited),
            )
        who = person_of(ident)
        try:
            if pending.invite is not None:
                # if it's still good now: it lets them past the allow-list, checked next. Only
                # someone the list refuses: the rest must still lose access by leaving it
                refused = store().login_refusal(ident, p.config) is not None
                accept_invite(pending.invite, who, admit=refused)
            if why := store().login_refusal(ident, p.config):
                if why[0] == "suspended":
                    raise suspended(who)
                hint = p.refusal_hint(ident)
                return refuse(
                    why[0],
                    f"<p><b>{html.escape(ident.login)}</b> may not log in here through {at}. Ask"
                    " an admin for an invitation, or use another account.</p>"
                    + (f"<p>{html.escape(hint)}</p>" if hint else "")
                    + f"<p>To use another account, log out of {at} first. Otherwise it"
                    " may pick the same one again.</p>" + try_again(pending.next),
                    who,
                )
            store().no_longer_a_guest(ident, p.config)
            addr, agent = client_of(request)
            secret, row = store().create(ident, kind="web", client_addr=addr, client_agent=agent)
        except InviteRefused as e:
            return refuse(e.reason, e.body, who, title=e.title, status=e.status)
        except HTTPException as e:
            # An invitation accepted above stays accepted: whole, recorded, and theirs to log in
            # with later. create() refuses someone suspended in between, as it would any login.
            if e.status_code == 403:
                x = suspended(who)
                return refuse(x.reason, x.body, who, title=x.title, status=x.status)
            return refuse(
                "access_unreadable", UNREADABLE + try_again(pending.next), who, status=503
            )
        who = store().principal(row)
        audit.emit(
            "auth.login",
            actor=who,
            subject=Subject("session", row["id"]),
            provider=p.name,
            via="web",
            client_addr=addr,
        )
        log.info("%s logged in through %s (session %s)", esc(who.name), p.name, row["id"])
        resp = RedirectResponse(pending.next, status_code=302)
        _forget(resp, LOGIN_COOKIE)
        _cookie(resp, COOKIE, secret, int(row["expires_at"] - row["created_at"]))
        return resp

    # -------------------------------------------------------------- an invitation's page
    # The secret is after the "#", which a browser never sends: invite.js posts it. No rate
    # limit: it's 32 random bytes, so guessing is hopeless, and a wrong one costs a file read.
    def suspended(person: Principal) -> InviteRefused:
        return InviteRefused(
            "suspended",
            "This account is suspended",
            f"<p><b>{html.escape(person.name)}</b> can't log in or accept invitations here. Ask"
            " an admin to restore it.</p>",
            403,
        )

    def accept_invite(sha256: str, person: Principal, *, admit: bool) -> invites.Accepted:
        try:
            return invites.accept(
                AccessFile.at(daemon.home), daemon.config, sha256, person, store(), admit=admit
            )
        except AccessError as e:
            who = html.escape(person.name)
            if e.code == "suspended":
                raise suspended(person) from None
            if e.code == "bad_account":
                raise InviteRefused(
                    "invite:bad_account",
                    "This account can't be used",
                    f"<p>HIL Lab can't give a role to <b>{who}</b>, because of the form of its id."
                    " The invitation still works: open its link again and use another account.</p>",
                    403,
                ) from None
            raise bad_invite() from None
        except (AuditUnavailable, ValueError, OSError) as e:
            log.error("an invitation couldn't be accepted: %s", type(e).__name__)
            raise InviteRefused(
                "invite:unavailable",
                "Can't accept the invitation now",
                "<p>The coordinator couldn't save the change, so nothing happened. The invitation"
                " still works: open its link again in a few minutes. If it keeps happening, tell"
                " the person who runs the coordinator.</p>",
                503,
            ) from None

    def bad_invite() -> InviteRefused:
        # the same for a guess as for a used one: it says nothing about which there were
        return InviteRefused(
            "invite:bad_invite",
            "This link no longer works",
            "<p>An invitation works once, for up to"
            f" {'1 day' if (n := auth_days(daemon.config)['invite']) == 1 else f'{n} days'}. This one was used, was cancelled or"
            " has expired, or part of the link is missing. A link also stops working when whoever made it may no"
            " longer invite people.</p>"
            "<p>Ask the person who sent it for a new one. If you already used it,"
            " <a href='/auth/login'>log in</a>.</p>",
            404,
        )

    def posted_invite(request: Request, form: dict[str, str]) -> tuple[Invite, str]:
        """The good invitation whose secret a page of ours posted, and its hash."""
        if request.headers.get("origin", "") != oidc.origin(public()):
            raise InviteRefused("invite:origin", "Refused", CROSS_SITE, 403)
        sha256 = sessions_mod.sha256(form.get("secret", ""))
        try:
            return invites.find(store().access(), sha256, daemon.config, store()), sha256
        except AccessError:
            raise bad_invite() from None
        except HTTPException:  # the access file can't be read; access() logged why
            raise InviteRefused(
                "access_unreadable", "Can't check the invitation now", UNREADABLE, 503
            ) from None

    def web_session(request: Request) -> dict[str, Any] | None:
        row = store().row_for(request, None)  # a browser's cookie, never a bearer
        return row if row is not None and row["kind"] == "web" else None

    def place(i: Invite) -> str:
        return html.escape(i.project or i.lab or "")

    @r.get("/auth/invite")
    def invite_page() -> HTMLResponse:
        """An invitation's link. The same page for everyone: its script posts the secret."""
        return page(
            "Your invitation",
            "<noscript><p>This page needs JavaScript. The code that opens your invitation is in"
            " a part of the link that browsers don't send, so a script has to read it.</p>"
            "<p>Turn on JavaScript for this site, then reload the page.</p></noscript>"
            "<p id='invite-status' role='status'></p>"
            "<script src='/auth/static/invite.js'></script>",
        )

    @r.post("/auth/invite")
    def invite_look(request: Request, form: dict[str, str] = posted) -> HTMLResponse:
        """What the invitation gives, and the ways to accept it. Changes nothing."""
        try:
            i, _ = posted_invite(request, form)
        except InviteRefused as e:
            return page(e.title, e.body, e.status)
        role = html.escape(i.role)
        kind = "project" if i.project is not None else "lab"
        until = html.escape(i.expires_at[:16].replace("T", " "))
        about = (
            f"<p><b>{html.escape(i.by)}</b> invites you to the {kind} <b>{place(i)}</b>.</p>"
            f"<dl><dt>Your role</dt><dd>{role}</dd>"
            f"<dt>You can</dt><dd>{ROLE_CAN[i.role]}</dd>"
            f"<dt>Accept by</dt><dd><time datetime='{html.escape(i.expires_at)}'>{until} UTC"
            "</time></dd></dl>"
        )
        row = web_session(request)
        if row is not None:
            me = store().principal(row)
            name = html.escape(me.name)
            if has_role(me, i):
                about += (
                    f"<p>You're logged in as <b>{name}</b>, which can already do this. Leave the"
                    " invitation for the person it's meant for, or accept it with another"
                    " account.</p>"
                )
            else:
                about += (
                    f"<p>You're logged in as <b>{name}</b>. The role goes to that account.</p>"
                    "<form method='post' action='/auth/invite/accept' class='actions'>"
                    f"<input type='hidden' name='csrf' value='{html.escape(row['csrf'])}'>"
                    f"<button class='btn'>Accept as {name}</button></form>"
                )
        buttons = "".join(
            "<li><button class='btn btn-secondary' name='provider'"
            f" value='{html.escape(p.name)}'>{provider_label(p)}</button></li>"
            for p in auth().providers
        )
        lead = (
            "<h2>Use another account</h2>"
            if row is not None
            else "<h2>Log in to accept</h2><p>The invitation works once, and the role goes to the"
            " account you log in with. Choose the one you want to use here.</p>"
        )
        return page(
            "You're invited",
            f"{about}{lead}<form method='post' action='/auth/invite/login'>"
            f"<ul class='providers'>{buttons}</ul></form>",
        )

    @r.post("/auth/invite/login", response_model=None)
    def invite_login(request: Request, form: dict[str, str] = posted) -> Response:
        """Start the login that accepts the invitation: ``{"url": ...}``, where to go. Not a
        redirect: the page's ``form-action`` would stop a form that ends at the provider."""
        try:
            _, sha256 = posted_invite(request, form)
        except InviteRefused as e:
            return page(e.title, e.body, e.status)
        name = form.get("provider", "")
        if name not in [p.name for p in auth().providers]:
            return page(
                "Login not available",
                f"<p>This coordinator has no login called <b>{html.escape(name)}</b>, so nothing"
                " was accepted. Reload this page to see the ones it has.</p>",
                404,
            )
        started = begin(request, provider(name), "/", sha256)
        if isinstance(started, HTMLResponse):
            return started
        url, binding = started
        resp = JSONResponse({"url": url})
        _cookie(resp, LOGIN_COOKIE, binding, int(LOGIN_TTL_S))
        return resp

    @r.post("/auth/invite/accept")
    def invite_accept(request: Request, form: dict[str, str] = posted) -> HTMLResponse:
        """Accept with the account that's logged in: the one the page showed, by its session's
        CSRF value."""
        try:
            _, sha256 = posted_invite(request, form)
            row = web_session(request)
            if row is None:
                return page(
                    "You're not logged in",
                    "<p>Your login ended. The invitation still works: reload this page and log in"
                    " to accept it.</p>",
                    401,
                )
            if not secrets.compare_digest(form.get("csrf", "").encode(), row["csrf"].encode()):
                # also when another account logged in since the page was shown
                raise InviteRefused(
                    "invite:csrf",
                    "Check the account",
                    "<p>Your login changed since this page was opened, so nothing was accepted."
                    " Reload the page to see which account you're using now.</p>",
                    403,
                )
            me = store().principal(row)
            done = accept_invite(sha256, me, admit=False)  # logged in: they may already
        except InviteRefused as e:
            return page(e.title, e.body, e.status)
        log.info("%s accepted invitation %s", esc(me.name), done.invite.id)
        name, where = html.escape(me.name), place(done.invite)
        said = (
            f"<p><b>{name}</b> was already a {html.escape(done.kept)} of <b>{where}</b>, so its role"
            " stays the same. The invitation is used up.</p>"
            if done.kept
            else f"<p><b>{name}</b> is now a {html.escape(done.invite.role)} of <b>{where}</b>.</p>"
        )
        to, label = ("/ui", "Open the dashboard") if dashboard_on() else ("/", "Continue")
        return page(
            "Invitation accepted",
            said + f"<p class='actions'><a class='btn' href='{to}'>{label}</a></p>",
        )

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
        if who.kind == "person" and who.token is not None:
            out["token"] = {"id": who.token.id, "name": who.token.name}
        if row is not None:
            out.update(
                provider=who.provider,
                login=who.login,
                display_name=row["name"],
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
        return page(
            "Log in with a browser",
            "<p>Only a browser login can approve a terminal's code. Log in here first.</p>"
            "<p class='actions'><a class='btn' href='/auth/login'>Log in</a></p>",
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
            note = (
                "<p class='err-input' id='code-err'>That code isn't valid. Check it against your"
                " terminal, or run <code>hil login</code> again for a new one.</p>"
                if code
                else ""
            )
            return page(
                "Log in your terminal",
                f"<p>You're logged in as <b>{html.escape(me.name)}</b>. Enter the code that"
                " <code>hil login</code> shows in your terminal.</p>"
                "<form method='get' action='/auth/device' class='row'>"
                "<label class='field'>Code<input class='input codeinput' name='code'"
                " autocomplete='off' autocapitalize='characters' spellcheck='false' autofocus"
                + (" aria-invalid='true' aria-describedby='code-err'" if code else "")
                + " required></label>"
                f"<button class='btn' type='submit'>Continue</button></form>{note}",
                200 if not code else 400,
            )
        csrf = html.escape(row["csrf"])
        uc = html.escape(d.user_code)
        halves = "".join(f"<span>{html.escape(x)}</span>" for x in d.user_code.split("-"))
        return page(
            "Log in your terminal",
            f"<p>A terminal is asking to log in as <b>{html.escape(me.name)}</b>. Check that yours"
            " shows this code:</p>"
            f"<div class='usercode' aria-label='Code {uc}'>{halves}</div>"
            f"<dl><dt>From</dt><dd class='mono'>{html.escape(d.client_addr)}</dd>"
            f"<dt>Client</dt><dd class='mono'>{html.escape(d.client_agent)}</dd></dl>"
            "<p>Approve only if you just ran <code>hil login</code> and the codes match. Whoever"
            " runs that terminal can do everything you can.</p>"
            "<form method='post' action='/auth/device' class='actions'>"
            f"<input type='hidden' name='user_code' value='{uc}'>"
            f"<input type='hidden' name='csrf' value='{csrf}'>"
            "<button class='btn' name='decision' value='approve'>Approve</button>"
            "<button class='btn btn-secondary' name='decision' value='deny'>Deny</button>"
            "</form>",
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
            return page(
                "You're not logged in",
                "<p>Log in first, then approve the terminal's code.</p>"
                "<p class='actions'><a class='btn' href='/auth/device'>Log in</a></p>",
                401,
            )
        if row["kind"] != "web":
            return _not_web()
        if request.headers.get("origin", "") != oidc.origin(public()):
            return page("Refused", CROSS_SITE, 403)
        if not csrf or not secrets.compare_digest(csrf, row["csrf"]):
            return page("Refused", CROSS_SITE, 403)
        d = store().device_by_user_code(user_code)
        if d is None or d.status != "pending":
            return page(
                "That code isn't valid any more",
                "<p>It was used or it expired. Run <code>hil login</code> again for a new one.</p>",
                400,
            )
        me = store().principal(row)
        if decision != "approve":
            d.status = "denied"
            return page("Denied", "<p>The terminal wasn't logged in. You can close this page.</p>")
        d.status, d.approved_by = "approved", row
        audit.emit(
            "auth.device_approved",
            actor=me,
            subject=Subject("person", me.id),
            client_addr=d.client_addr,
            client_agent=d.client_agent,
        )
        return page(
            "Approved", "<p>Go back to your terminal: it's logging in. You can close this page.</p>"
        )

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
            groups_missing=live["groups_missing"],
            hosted_domain=live["hosted_domain"],
        )
        secret, row = store().create(
            ident,
            kind="cli",
            client_addr=d.client_addr,
            client_agent=d.client_agent,
            authenticated_at=live["authenticated_at"],  # not now: no fresher than the login
            expires_by=live["expires_at"],  # never outlives the session that approved it
            approved_by=live["id"],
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
        log.info("%s logged in a command line (session %s)", esc(who.name), row["id"])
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

    @r.get("/auth/people")
    def people_list(who: Principal = manage) -> dict[str, Any]:
        """Everyone who has logged in, latest login first, and what they may do.

        ``people``: each person's ``state``: ``suspended`` (``suspension`` says by whom, when and
        why), ``waiting`` (may log in, but has no role) or ``active``; their ``roles``, with what
        each comes ``from``: a ``grant`` (its id, ``by`` whom and ``at`` when) or the ``path`` of
        an ``auth.admins`` entry (``group``: a team, org or group, known only as of
        ``last_login_at``); ``config_admin``, whether ``auth.admins`` names them; ``sessions``,
        how many are live; ``may_log_in``, whether the provider's allow-list or an accepted
        invitation still lets them in (if not, their roles give them nothing);
        ``pinned_to_another``, subjects that name them but are pinned to another id, and so give
        no role. Someone suspended is listed even when their login is forgotten, with null login
        times. ``unmatched``: the subjects of grants and ``auth.admins`` that match nobody who
        has logged in. Only looks: nothing is changed. ``/access`` changes roles."""
        require_fresh(who, "sessions.manage", daemon.config)
        return people.overview(store(), daemon.config)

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
