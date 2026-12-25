"""Login and people as a plug-in (decision 0020): OIDC providers, sessions, people's roles and
their management, ``/auth/*``, ``/access`` and ``hillab login``. Active with ``auth:`` in ``config.yaml``.
What a principal may do is core's (``hillab.policy``)."""

from __future__ import annotations

from typing import Any


class AuthPlugin:
    name = "auth"

    def configured(self, config: Any) -> bool:
        return config.auth is not None

    def daemon_init(self, daemon: Any) -> None:
        from hillab.plugins import StartRefused
        from hillab.service.auth import roles
        from hillab.service.auth.sessions import SessionTable

        if why := roles.start_refusal(daemon.config):
            raise StartRefused(why)
        daemon.sessions = SessionTable(daemon)

    def start(self, daemon: Any) -> None:
        import logging

        from fastapi import HTTPException

        from hillab.service.auth import roles

        try:
            access = daemon.sessions.access()
        except HTTPException:
            return  # logged there; people are refused until it's fixed, everything else works
        for w in roles.access_warnings(daemon.config, access):
            logging.getLogger("hillab.roles").warning("%s", w)

    def identify(self, daemon: Any, request: Any, bearer: str, caller: list[Any]) -> Any:
        """A session, by ``Authorization: Bearer hlsess_...`` or the browser's cookie (with
        its CSRF check), or someone's personal token; None for any other credential."""
        from fastapi import HTTPException

        from hillab.service.auth import standing
        from hillab.service.auth.sessions import COOKIE, SESSION_PREFIX

        sessions = getattr(daemon, "sessions", None)
        if sessions is None:
            return None  # no login here: a session-shaped credential is nobody's
        if (p := standing.identify(sessions, bearer, caller)) is not None:
            return p
        if not (bearer.startswith(SESSION_PREFIX) or (not bearer and request.cookies.get(COOKIE))):
            return None
        p = sessions.resolve(request, bearer or None)
        if p is None:
            raise HTTPException(401, "a valid token is required (Authorization: Bearer ...)")
        caller.append(p)
        why = sessions.check_csrf(request, p, via_bearer=bool(bearer))
        if why:
            raise HTTPException(403, why)
        return p

    def require_fresh(self, principal: Any, action: str, config: Any) -> None:
        from hillab.service.auth.sessions import require_fresh

        require_fresh(principal, action, config)

    def comment_refusal(
        self, daemon: Any, repo: str | None, login: str, author_id: int | str | None
    ) -> str | None:
        from hillab.service.auth import comments

        return comments.refusal(daemon, repo, login, author_id)

    def config_errors(self, config: Any) -> list[str]:
        from hillab.service.auth import oidc, roles

        return [*roles.validate_config(config), *oidc.validate_config(config)]

    def metadata(self) -> list[Any]:
        from hillab.service.auth.people import person_meta
        from hillab.service.auth.sessions import session_meta

        return [session_meta, person_meta]

    def index_foreign(self, index: Any) -> None:
        from sqlalchemy import delete

        from hillab.service.auth.people import person_t
        from hillab.service.auth.sessions import session_t

        with index._lock, index.engine.begin() as c:  # another results tree's logins
            c.execute(delete(session_t))
            c.execute(delete(person_t))

    def stored_credential(self, url: str) -> str | None:
        from hillab.service.auth import credentials

        return credentials.load(url)

    def routers(self, daemon: Any, need: Any, *, tcp: bool) -> list[Any]:
        from hillab.service.auth import access_routes, invite_routes, personal_routes, routes

        return [
            routes.router(daemon, need, tcp=tcp),
            access_routes.router(daemon, need, tcp=tcp),
            invite_routes.router(daemon, need, tcp=tcp),
            personal_routes.router(daemon, need, tcp=tcp),
        ]

    def commands(self, app: Any) -> None:
        from hillab.service.auth.access_cli import access_app
        from hillab.service.auth.cli import login, logout, session_app, whoami

        app.command("login")(login)
        app.command("logout")(logout)
        app.command("whoami")(whoami)
        app.add_typer(session_app, name="session")
        app.add_typer(access_app, name="access")


plugin = AuthPlugin()
