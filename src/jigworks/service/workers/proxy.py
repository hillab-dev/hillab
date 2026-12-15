"""The station proxy (decision 0015, section 3): an attempt's driver calls, through the daemon.

The routes mirror the agent's (D18) under ``/attempts/{attempt}/stations/{station}``, so the
attempt's process uses the ordinary remote client with this as its agent's URL and its attempt
token as the key. Each call is checked against the attempt's grant (``service/workers/grants.py``) and
forwarded to the station's agent with the agent's key or the agent's lease token, which never
leave the daemon. A call for a station the attempt didn't lease, or after the attempt ended, is
refused and noted in the grant's log.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response

from jigworks.remote import protocol
from jigworks.remote.protocol import AgentUnreachable, error_json
from jigworks.service.workers.grants import UPLOAD_CAP_BYTES, AttemptGrant, GrantError, Grants

OP_TIMEOUT_S = 1000.0  # past the client's own (a big image through a slow probe)


def _bearer(headers: Any) -> str | None:
    auth = headers.get("authorization", "")
    return auth.removeprefix("Bearer ").strip() or None


def _refusal(e: GrantError) -> JSONResponse:
    return JSONResponse(
        {"error": {"type": "DriverError", "code": e.code, "message": str(e), "detail": None}},
        status_code=e.status,
    )


async def _refused(e: GrantError, request: Request) -> JSONResponse:
    """A refusal, once the request's body is read: a socket closed with a body unread is reset,
    and a reset can lose the refusal's own body (its code) on the way to the caller."""
    with contextlib.suppress(Exception):
        await request.body()
    return _refusal(e)


def _unreachable(e: AgentUnreachable) -> JSONResponse:
    return JSONResponse({"error": error_json(e)}, status_code=502)


def forward(
    agent: Any, method: str, path: str, body: bytes | None, token: str, timeout: float
) -> tuple[int, bytes, str]:
    """One call to the agent: (status, body, content type); AgentUnreachable if it can't be
    reached. The agent's errors pass through as they are."""
    headers = {"Authorization": f"Bearer {token}"}
    if body is not None and method != "PUT":
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        agent.url.rstrip("/") + path, data=body, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers.get("content-type", "")
    except urllib.error.HTTPError as e:
        try:
            data = e.read()
        except (OSError, http.client.HTTPException):  # the agent closed after its status line
            data = b""
        return e.code, data, e.headers.get("content-type", "") if data else ""
    except (TimeoutError, urllib.error.URLError, OSError) as e:
        who = getattr(agent, "label", None) or f"agent {agent.name}, from the coordinator,"
        raise AgentUnreachable(f"{who} unreachable: {getattr(e, 'reason', e)}") from None


def _reply(status: int, body: bytes, ctype: str) -> Response:
    return Response(body, status_code=status, media_type=ctype or None)


def add_station_proxy(app: FastAPI | APIRouter, grants: Callable[[], Grants | None]) -> None:
    prefix = "/attempts/{attempt}/stations/{station}"

    def check(attempt: str, station: str, token: str | None) -> tuple[AttemptGrant, Any]:
        g = grants()
        if g is None:
            raise GrantError(404, "no_proxy", "this daemon runs no attempts through its proxy")
        sid = station.replace("~", "/")
        grant = g.check(attempt, token, sid)
        return grant, grant.stations[sid]

    def lease_token(grant: AttemptGrant, sid: str, lease_id: str) -> str:
        held = grant.leases.get(lease_id)
        if held is None or held[0] != sid:
            grant.note(f"refused: lease {lease_id} is not this attempt's on {sid}")
            raise GrantError(403, "not_leased", f"lease {lease_id} is not this attempt's")
        return held[1]

    @app.post(prefix + "/leases", include_in_schema=False)
    async def open_lease(attempt: str, station: str, request: Request) -> Response:
        try:
            grant, st = check(attempt, station, _bearer(request.headers))
            body = await request.json()
            if str(body.get("station", "")).replace("~", "/") != st.qualified_id:
                raise GrantError(403, "not_leased", "the lease must be for the URL's station")
            payload = json.dumps(
                {"station": st.qualified_id, "holder": f"attempt {attempt}"}
            ).encode()
            status, raw, ctype = await asyncio.to_thread(
                forward, st.agent, "POST", "/leases", payload, st.agent.resolved_key(), 120
            )
        except GrantError as e:
            return await _refused(e, request)
        except AgentUnreachable as e:
            return _unreachable(e)
        if status != 201:
            return _reply(status, raw, ctype)
        got = json.loads(raw)
        grant.leases[got["lease_id"]] = (st.qualified_id, got["token"])
        # no lease token for the attempt: it keeps using its attempt token (which a sandbox
        # doesn't see either: its relay adds it)
        return JSONResponse({**got, "token": ""}, status_code=201)

    @app.post(prefix + "/leases/{lease_id}/{op:path}", include_in_schema=False)
    async def lease_op(
        attempt: str, station: str, lease_id: str, op: str, request: Request
    ) -> Response:
        try:
            grant, st = check(attempt, station, _bearer(request.headers))
            token = lease_token(grant, st.qualified_id, lease_id)
            timeout = protocol.HEARTBEAT_S if op == "heartbeat" else OP_TIMEOUT_S
            status, raw, ctype = await asyncio.to_thread(
                forward,
                st.agent,
                "POST",
                f"/leases/{lease_id}/{op}",
                await request.body() or b"{}",
                token,
                timeout,
            )
        except GrantError as e:
            return await _refused(e, request)
        except AgentUnreachable as e:
            grant.saw("agent_unreachable")
            return _unreachable(e)
        if op == "end" and status < 400:
            grant.leases.pop(lease_id, None)
        if status >= 400:  # a driver error the agent reported: the station's, maybe
            try:
                grant.saw(str(json.loads(raw)["error"].get("code") or "agent_error"))
            except (ValueError, KeyError, TypeError, AttributeError):
                grant.saw("agent_error")
        return _reply(status, raw, ctype)

    @app.head(prefix + "/artifacts/{digest}", include_in_schema=False)
    async def has_artifact(attempt: str, station: str, digest: str, request: Request) -> Response:
        try:
            grant, st = check(attempt, station, _bearer(request.headers))
            token = next((t for s, t in grant.leases.values() if s == st.qualified_id), None)
            if token is None:
                raise GrantError(403, "not_leased", "lease the station before uploading to it")
            status, _, _ = await asyncio.to_thread(
                forward, st.agent, "HEAD", f"/artifacts/{digest}", None, token, 60
            )
        except GrantError as e:
            return Response(status_code=e.status)
        except AgentUnreachable:
            return Response(status_code=502)
        return Response(status_code=status)

    @app.put(prefix + "/artifacts/{digest}", include_in_schema=False)
    async def put_artifact(attempt: str, station: str, digest: str, request: Request) -> Response:
        try:
            grant, st = check(attempt, station, _bearer(request.headers))
            token = next((t for s, t in grant.leases.values() if s == st.qualified_id), None)
            if token is None:
                raise GrantError(403, "not_leased", "lease the station before uploading to it")
            data = await request.body()
            if grant.uploaded + len(data) > UPLOAD_CAP_BYTES:
                grant.note(f"refused: upload of {len(data)} bytes past the attempt's cap")
                raise GrantError(
                    413,
                    "upload_cap",
                    f"attempt {attempt} may upload {UPLOAD_CAP_BYTES >> 20} MiB to its stations",
                )
            grant.uploaded += len(data)
            status, raw, ctype = await asyncio.to_thread(
                forward, st.agent, "PUT", f"/artifacts/{digest}", data, token, 300
            )
        except GrantError as e:
            return await _refused(e, request)
        except AgentUnreachable as e:
            return _unreachable(e)
        return _reply(status, raw, ctype)

    @app.websocket(prefix + "/leases/{lease_id}/streams/console/{role}")
    async def console(ws: WebSocket, attempt: str, station: str, lease_id: str, role: str) -> None:
        from websockets.asyncio.client import connect

        try:
            grant, st = check(attempt, station, _bearer(ws.headers))
            token = lease_token(grant, st.qualified_id, lease_id)
        except GrantError as e:
            await ws.close(code=4403, reason=str(e)[:120])
            return
        url = st.agent.url.rstrip("/").replace("http", "ws", 1)
        try:
            upstream = await connect(
                f"{url}/leases/{lease_id}/streams/console/{role}",
                additional_headers={"Authorization": f"Bearer {token}"},
                open_timeout=15,
                max_size=None,
            )
        except Exception as e:
            await ws.close(code=4502, reason=f"agent {st.agent.name}: {e}"[:120])
            return
        await ws.accept()
        loop = asyncio.get_running_loop()

        def cut() -> None:  # the attempt ended: its console streams end with it
            asyncio.run_coroutine_threadsafe(upstream.close(), loop)

        grant.on_revoke.append(cut)
        if grant.revoked:
            cut()

        async def down() -> None:  # the board's output, with the agent's timestamps
            async for msg in upstream:
                await ws.send_text(msg if isinstance(msg, str) else msg.decode())

        async def up() -> None:  # what the test types
            while True:
                await upstream.send(await ws.receive_bytes())

        tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            with contextlib.suppress(ValueError):
                grant.on_revoke.remove(cut)
            for t in tasks:
                t.cancel()
            with contextlib.suppress(Exception):
                await upstream.close()
            with contextlib.suppress(Exception):
                await ws.close()
