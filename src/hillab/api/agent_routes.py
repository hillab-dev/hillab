"""Agents: registration, adoption, the list, their tunnels; and stopping the daemon."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException

from hillab import policy
from hillab.api.access import Access
from hillab.api.models import AgentAdopt, AgentRegistration, Ok
from hillab.principal import Principal, from_token
from hillab.remote.tunnel import add_tunnel_route

if TYPE_CHECKING:
    from hillab.sched.daemon import Daemon


def router(daemon: Daemon, acc: Access, *, tcp: bool) -> APIRouter:
    r = APIRouter()
    forbid = acc.forbid
    agent_scope = acc.agent_scope
    shutdown_scope = acc.shutdown_scope
    store = acc.store

    def authorize_tunnel(websocket: Any) -> str | None:
        name = str(websocket.path_params.get("name", ""))
        if not tcp:
            daemon.tunnel_without_token(name)
            return None
        auth = websocket.headers.get("authorization", "")
        token = store.check(auth.removeprefix("Bearer ").strip()) if auth else None
        if token is None:
            return "a valid token is required"
        if not policy.may(from_token(token), "agent.register"):
            return f"token {token.name!r} lacks scope 'agent'"
        # an agent's name belongs to the token that first registered it: no other token may
        # open its tunnel, and a registration through a tunnel needs the tunnel's own token
        why = daemon.claim_tunnel(name, from_token(token).id)
        if why:
            return why
        return None

    add_tunnel_route(r, lambda: daemon.tunnels, authorize_tunnel)

    @r.post("/agents/register")
    def register_agent(body: AgentRegistration, token: Principal = agent_scope) -> dict[str, Any]:
        """A `hil agent` offers its stations; repeated every few seconds as its heartbeat.
        A token restricted to labs registers stations in those labs only."""
        for lab in sorted({str(s.get("lab") or "") for s in body.stations}):
            if not policy.may(token, "agent.register", lab=lab, config=daemon.config):
                raise forbid(token, f"lab {lab!r}: it can't register stations there")
        try:
            # bound to the registering token (stream DAEMON adds the parameter)
            return daemon.register_agent(body.model_dump(), principal=token)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    def _socket_only(p: Principal, what: str) -> None:
        if not p.local:
            raise HTTPException(
                403, f"{what} is done on the coordinator itself (the Unix socket), not over TCP"
            )

    @r.post("/agents/{name}/adopt")
    def adopt_agent(
        name: str, body: AgentAdopt, token: Principal = shutdown_scope
    ) -> dict[str, Any]:
        """Bind an agent name to the token it registers with (`hil agent adopt`; Unix
        socket only). A name the coordinator knows with no owner is refused to every token
        until then."""
        _socket_only(token, "adopting an agent")
        try:
            return daemon.adopt_agent(name, body.token, actor=token)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @r.post("/agents/{name}/disown")
    def disown_agent(name: str, token: Principal = shutdown_scope) -> dict[str, Any]:
        """Unbind an agent name from its token (`hil agent disown`; Unix socket only)."""
        _socket_only(token, "disowning an agent")
        try:
            return daemon.disown_agent(name, actor=token)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @r.post("/shutdown", status_code=202, response_model=Ok)
    def shutdown(_: Principal = shutdown_scope) -> Ok:
        """Stop the daemon (running jobs finish their teardown)."""
        daemon.stop_event.set()
        return Ok()

    return r
