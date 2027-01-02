"""The station proxy: driver calls through the daemon (decisions 0015 and 0022).

The routes mirror the agent's (D18) under a grant's prefix:
``/attempts/{grant}/stations/{station}`` for an attempt (the ``workers`` plug-in), and
``/leases/{grant}/stations/{station}`` for an interactive lease (core). The caller uses the
ordinary remote client with that as its agent's URL and its grant's token as the key. Each call
is checked against the grant (``remote/grants.py``) and forwarded to the station's agent with
the agent's key or the agent's lease token, which never leave the daemon. A call for a station
the grant doesn't hold, or after it ended, is refused and noted in the grant's log.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response

from hillab.remote import protocol
from hillab.remote.artifacts import BodyReader, forward
from hillab.remote.grants import Grant, GrantError, Grants
from hillab.remote.protocol import AgentUnreachable, error_json
from hillab.remote.waits import WAIT_HEADER, lease_wait, proxy_wait, teardown_wait

UPLOAD_S = 1000.0  # no progress on an upload, or its check at the end, for this long


def _bearer(headers: Any) -> str | None:
    auth = headers.get("authorization", "")
    return auth.removeprefix("Bearer ").strip() or None


def _refusal(e: GrantError) -> JSONResponse:
    return JSONResponse(
        {"error": {"type": "DriverError", "code": e.code, "message": str(e), "detail": None}},
        status_code=e.status,
    )


DRAIN_CAP = 1 << 20  # a refused body read this far, no further (decision 0027)


async def _refused(e: GrantError, request: Request) -> JSONResponse:
    """A refusal, once the request's body is read: a socket closed with a body unread is reset,
    and a reset can lose the refusal's own body (its code) on the way to the caller. Read up to
    :data:`DRAIN_CAP` only: a refused caller may be anyone, and its body is never held."""
    with contextlib.suppress(Exception):
        got = 0
        async for chunk in request.stream():
            got += len(chunk)
            if got > DRAIN_CAP:
                break
    return _refusal(e)


def _unreachable(e: AgentUnreachable) -> JSONResponse:
    return JSONResponse({"error": error_json(e)}, status_code=502)


def _reply(status: int, body: bytes, ctype: str) -> Response:
    return Response(body, status_code=status, media_type=ctype or None)


ATTEMPTS = "/attempts/{attempt}/stations/{station}"
LEASES = "/leases/{attempt}/stations/{station}"


def keep_alive(grants: Grants) -> None:
    """Heartbeat the agent leases interactive leases keep open between their holders'
    commands (the agent tears a station down after ``protocol.LOST_S`` without one); forget
    those the agent has ended (it restarted, or gave up on the link)."""
    for grant in grants.all():
        for lease_id, (sid, token) in list(grant.leases.items()):
            st = grant.stations.get(sid)
            if st is None or st.agent is None:
                continue
            try:
                status, *_ = forward(
                    st.agent,
                    "POST",
                    f"/leases/{lease_id}/heartbeat",
                    b"{}",
                    token,
                    protocol.HEARTBEAT_S,
                )
            except AgentUnreachable:
                continue  # the link: the agent decides after LOST_S
            if status == 410:
                grant.leases.pop(lease_id, None)
                grant.kept.pop(lease_id, None)


def end_agent_leases(grant: Grant) -> None:
    """End the agent leases opened through ``grant`` (its holder may not have), so the
    station's teardown and canary find it free."""
    for lease_id, (sid, token) in list(grant.leases.items()):
        st = grant.stations.get(sid)
        if st is None or st.agent is None:
            continue
        with contextlib.suppress(Exception):  # teardown runs on the agent: allow for it
            forward(st.agent, "POST", f"/leases/{lease_id}/end", b"{}", token, teardown_wait(st))
        grant.leases.pop(lease_id, None)
        grant.kept.pop(lease_id, None)


def add_station_proxy(
    app: FastAPI | APIRouter, grants: Callable[[], Grants | None], prefix: str = ATTEMPTS
) -> None:
    """The proxy's routes under ``prefix`` (``ATTEMPTS`` or ``LEASES``), for ``grants``'s
    grants. The path parameter is named ``attempt`` for both: the grant's id."""

    def check(attempt: str, station: str, token: str | None) -> tuple[Grant, Any]:
        g = grants()
        if g is None:
            raise GrantError(404, "no_proxy", "this daemon runs no attempts through its proxy")
        sid = station.replace("~", "/")
        grant = g.check(attempt, token, sid)
        st = grant.stations[sid]
        if st.agent is None:
            raise GrantError(
                409,
                "no_agent",
                f"station {sid} is served by the coordinator itself, not an agent: reach it on "
                "the coordinator's host (decision 0022)",
            )
        return grant, st

    def lease_token(grant: Grant, sid: str, lease_id: str) -> str:
        held = grant.leases.get(lease_id)
        if held is None or held[0] != sid:
            grant.note(f"refused: lease {lease_id} is not this {grant.kind}'s on {sid}")
            raise GrantError(403, "not_leased", f"lease {lease_id} is not this {grant.kind}'s")
        return held[1]

    @app.post(prefix + "/leases", include_in_schema=False)
    async def open_lease(attempt: str, station: str, request: Request) -> Response:
        try:
            grant, st = check(attempt, station, _bearer(request.headers))
            body = await request.json()
            if str(body.get("station", "")).replace("~", "/") != st.qualified_id:
                raise GrantError(403, "not_leased", "the lease must be for the URL's station")
            if grant.kind == "lease":  # one agent lease for the whole interactive lease
                for kept_id, (sid, _) in grant.leases.items():
                    if sid == st.qualified_id and kept_id in grant.kept:
                        return JSONResponse({**grant.kept[kept_id], "token": ""}, status_code=201)
            grant.touch()
            payload = json.dumps(
                {"station": st.qualified_id, "holder": f"{grant.kind} {attempt}"}
            ).encode()
            status, raw, ctype, _ = await asyncio.to_thread(
                forward,
                st.agent,
                "POST",
                "/leases",
                payload,
                st.agent.resolved_key(),
                lease_wait(st),
            )
        except GrantError as e:
            return await _refused(e, request)
        except AgentUnreachable as e:
            return _unreachable(e)
        if status != 201:
            return _reply(status, raw, ctype)
        got = json.loads(raw)
        grant.leases[got["lease_id"]] = (st.qualified_id, got["token"])
        if grant.kind == "lease":
            grant.kept[got["lease_id"]] = {k: v for k, v in got.items() if k != "token"}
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
            if op == "end" and grant.kind == "lease":
                # kept for the next command: the station stays as the holder left it (powered,
                # flashed) until the interactive lease ends, which ends this one too
                await request.body()
                return JSONResponse({"ok": True, "message": "kept for the lease", "actions": ""})
            timeout = (
                protocol.HEARTBEAT_S
                if op == "heartbeat"
                else proxy_wait(request.headers.get(WAIT_HEADER))
            )
            payload = await request.body() or b"{}"
            busy = op != "heartbeat"
            if busy:
                grant.touch()
                grant.streams += 1  # in flight: a long flash or oeqa run isn't idle
            if _changes(op, payload):
                grant.changed = True  # the station's canary runs when a lease ends
            try:
                status, raw, ctype, _ = await asyncio.to_thread(
                    forward,
                    st.agent,
                    "POST",
                    f"/leases/{lease_id}/{op}",
                    payload,
                    token,
                    timeout,
                )
            finally:
                if busy:
                    grant.streams -= 1
                    grant.touch()
        except GrantError as e:
            return await _refused(e, request)
        except AgentUnreachable as e:
            grant.saw("agent_unreachable")
            return _unreachable(e)
        if op == "end" and status < 400:
            grant.leases.pop(lease_id, None)
        if (did := _action(op, payload)) is not None:
            await asyncio.to_thread(_audit, grant, st.qualified_id, did, status < 400)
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
            status, _, _, kept = await asyncio.to_thread(
                forward, st.agent, "HEAD", f"/artifacts/{digest}", None, token, 60
            )
        except GrantError as e:
            return Response(status_code=e.status)
        except AgentUnreachable:
            return Response(status_code=502)
        return Response(status_code=status, headers=kept)  # a partial upload's Upload-Offset

    @app.put(prefix + "/artifacts/{digest}", include_in_schema=False)
    async def put_artifact(attempt: str, station: str, digest: str, request: Request) -> Response:
        try:
            grant, st = check(attempt, station, _bearer(request.headers))
            token = next((t for s, t in grant.leases.values() if s == st.qualified_id), None)
            if token is None:
                raise GrantError(403, "not_leased", "lease the station before uploading to it")
            length = int(request.headers.get("content-length") or -1)
            if length < 0:
                raise GrantError(411, "length_required", "an upload must give its Content-Length")
            if grant.uploaded + length > grant.upload_cap:
                grant.note(f"refused: upload of {length} bytes past the {grant.kind}'s cap")
                raise GrantError(
                    413,
                    "upload_cap",
                    f"{grant.kind} {attempt} may upload {grant.upload_cap >> 20} MiB to its "
                    "stations",
                )
            grant.uploaded += length
            grant.touch()
            # streamed on as it arrives, never held (decision 0022, section 5)
            body = BodyReader(request.stream(), asyncio.get_running_loop())
            headers = {"Content-Length": str(length), "Content-Type": "application/octet-stream"}
            if rng := request.headers.get("content-range"):
                headers["Content-Range"] = rng
            grant.streams += 1  # in flight: a long upload isn't idle
            try:
                # its reply comes after the agent checks the whole image's digest
                status, raw, ctype, kept = await asyncio.to_thread(
                    forward,
                    st.agent,
                    "PUT",
                    f"/artifacts/{digest}",
                    body,
                    token,
                    UPLOAD_S,
                    headers,
                )
            finally:
                grant.streams -= 1
                grant.touch()
        except GrantError as e:
            return await _refused(e, request)
        except AgentUnreachable as e:
            return _unreachable(e)
        return Response(raw, status_code=status, media_type=ctype or None, headers=kept)

    @app.websocket(prefix + "/leases/{lease_id}/streams/tcp/{role}/{port}")
    async def tcp(
        ws: WebSocket, attempt: str, station: str, lease_id: str, role: str, port: int
    ) -> None:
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
                f"{url}/leases/{lease_id}/streams/tcp/{role}/{port}",
                additional_headers={"Authorization": f"Bearer {token}"},
                open_timeout=30,
                max_size=None,
            )
        except Exception as e:  # the agent refused it (not forwarded) or can't reach it
            reason = getattr(getattr(e, "rcvd", None), "reason", "") or str(e)
            await ws.close(code=4502, reason=f"agent {st.agent.name}: {reason}"[:120])
            return
        # a forward can change the board (ssh in, write files): the canary runs at the end
        grant.changed = True
        did = {"role": role, "action": "forward", "port": port}
        await asyncio.to_thread(_audit, grant, st.qualified_id, did, True)
        grant.touch()
        await ws.accept()
        loop = asyncio.get_running_loop()

        def cut() -> None:
            asyncio.run_coroutine_threadsafe(upstream.close(), loop)

        grant.on_revoke.append(cut)
        grant.streams += 1
        if grant.revoked:
            cut()

        async def down() -> None:
            async for msg in upstream:
                await ws.send_bytes(msg if isinstance(msg, bytes) else msg.encode())

        async def up() -> None:
            while True:
                await upstream.send(await ws.receive_bytes())

        tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            grant.streams -= 1
            grant.touch()
            with contextlib.suppress(ValueError):
                grant.on_revoke.remove(cut)
            for t in tasks:
                t.cancel()
            with contextlib.suppress(Exception):
                await upstream.close()
            with contextlib.suppress(Exception):
                await ws.close()

    @app.websocket(prefix + "/leases/{lease_id}/streams/console/{role}")
    @app.websocket(prefix + "/leases/{lease_id}/streams/console/{role}/{name}")
    async def console(
        ws: WebSocket,
        attempt: str,
        station: str,
        lease_id: str,
        role: str,
        name: str | None = None,
    ) -> None:
        from urllib.parse import quote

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
                f"{url}/leases/{lease_id}/streams/console/{role}"
                + (f"/{quote(name, safe='')}" if name is not None else ""),
                additional_headers={"Authorization": f"Bearer {token}"},
                open_timeout=15,
                max_size=None,
            )
        except Exception as e:
            await ws.close(code=4502, reason=f"agent {st.agent.name}: {e}"[:120])
            return
        did = {"role": role, "action": "console", **({"console": name} if name else {})}
        await asyncio.to_thread(_audit, grant, st.qualified_id, did, True)
        await ws.accept()
        loop = asyncio.get_running_loop()

        def cut() -> None:  # the attempt ended: its console streams end with it
            asyncio.run_coroutine_threadsafe(upstream.close(), loop)

        grant.on_revoke.append(cut)
        grant.streams += 1
        if grant.revoked:
            cut()

        async def down() -> None:  # the board's output, with the agent's timestamps
            async for msg in upstream:
                text = msg if isinstance(msg, str) else msg.decode()
                note_console_gone(grant, text)
                await ws.send_text(text)

        async def up() -> None:  # what the test types
            while True:
                await upstream.send(await ws.receive_bytes())

        tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            grant.streams -= 1
            grant.touch()
            with contextlib.suppress(ValueError):
                grant.on_revoke.remove(cut)
            for t in tasks:
                t.cancel()
            with contextlib.suppress(Exception):
                await upstream.close()
            with contextlib.suppress(Exception):
                await ws.close()


def note_console_gone(grant: Grant, text: str) -> None:
    """A console stream's ``gone`` message (its port or probe went: device_gone) is an error
    the proxy saw, like a failed operation's: a sandboxed test that reports it gets a station
    diagnosis, not a test one (job_attempts.as_data)."""
    if '"gone"' not in text:  # cheap: most messages are the board's output
        return
    try:
        msg = json.loads(text)
    except ValueError:
        return
    if isinstance(msg, dict) and msg.get("t") == "gone":
        error = msg.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        grant.saw(str(code or "device_gone"))


# node operations that only read: anything else a lease's holder runs (an oeqa suite installs
# and writes on the board) gets the station's canary when the lease ends
READ_ONLY_OPS = frozenset({"self_check", "network_host"})


AUDITED_FILES = 20  # of one flash, by name and digest


def _action(op: str, payload: bytes) -> dict[str, Any] | None:
    """What a proxied operation does to the board, for the audit log; None: nothing, or a read."""
    parts = op.split("/")
    if parts[0] != "nodes" or len(parts) < 3:
        return None
    role, what = parts[1], parts[-1]
    if what != "call":
        return None if what in READ_ONLY_OPS else {"role": role, "action": what}
    try:
        body = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    slot, name = body.get("slot"), body.get("op")
    if slot == "power" and name in ("on", "off", "cycle"):
        return {"role": role, "action": f"power {name}"}
    if slot != "flash" or name not in ("flash", "erase", "reset"):
        return None
    did: dict[str, Any] = {"role": role, "action": name}
    kwargs = body.get("kwargs")
    if name == "flash" and isinstance(kwargs, dict):
        files = kwargs.get("files")
        files = files if isinstance(files, dict) else {}
        did["artifact"] = kwargs.get("artifact")
        did["files"] = [
            {"name": str(k)[:200], "sha256": str(v)[:80]}
            for k, v in list(files.items())[:AUDITED_FILES]
        ]
    return did


def _audit(grant: Grant, sid: str, did: dict[str, Any], ok: bool) -> None:
    """Record what an interactive lease's holder did (an attempt's calls are in its own log)."""
    if grant.kind != "lease" or grant.actor is None:
        return
    from hillab import audit

    audit.emit(
        "lease.used",
        actor=grant.actor,
        subject=audit.Subject("lease", grant.id),
        lab=sid.split("/", 1)[0],
        outcome="ok" if ok else "error",
        station=sid,
        **did,
    )


def _changes(op: str, payload: bytes) -> bool:
    """Whether a proxied operation can change the board: a flash or erase through the generic
    call, or a node operation other than a read."""
    if op in ("heartbeat", "end") or op.startswith("instruments/"):
        return False
    if not op.endswith("/call"):  # `identify` resets the board and no more, as `reset` does
        return op.rsplit("/", 1)[-1] not in READ_ONLY_OPS | {"identify"}
    try:
        body = json.loads(payload)
    except ValueError:
        return False
    return (
        isinstance(body, dict)
        and body.get("slot") == "flash"
        and body.get("op")
        in (
            "flash",
            "erase",
        )
    )
