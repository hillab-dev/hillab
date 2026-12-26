"""The sandbox's relay (decision 0015, section 4): its one way out, to the coordinator.

A worker serves this on a Unix socket mounted into the attempt's container. It forwards only
the attempt's own station-proxy routes (``/attempts/<attempt>/...``) to the coordinator, adding
the attempt's token itself: what runs in the sandbox never sees the token, and the socket stops
answering when the attempt ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse, Response

from hillab.remote.artifacts import BodyReader, forward
from hillab.remote.protocol import AgentUnreachable, error_json
from hillab.remote.waits import HOP_S, WAIT_HEADER, proxy_wait


def _refused(message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"type": "DriverError", "code": "not_leased", "message": message}},
        status_code=403,
    )


def relay_app(coordinator: str, attempt: str, token: str) -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    prefix = f"/attempts/{attempt}/stations/"
    upstream = SimpleNamespace(
        url=coordinator.rstrip("/"), name="coordinator", label="the coordinator"
    )

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "HEAD"])
    async def http(path: str, request: Request) -> Response:
        full = "/" + path
        if not full.startswith(prefix) or ".." in full:
            return _refused(f"the sandbox reaches only its attempt's stations, not {full}")
        headers: dict[str, str] = {}
        body: Any = None
        if request.method == "PUT":  # an upload: streamed through, not held (decision 0022)
            body = BodyReader(request.stream(), asyncio.get_running_loop())
            for h in ("content-length", "content-range", "content-type"):
                if v := request.headers.get(h):
                    headers[h.title()] = v
        elif request.method == "POST":
            body = await request.body()
            if v := request.headers.get(WAIT_HEADER):
                headers[WAIT_HEADER] = v
        # one hop more than the coordinator's own proxy, which answers first
        wait = proxy_wait(request.headers.get(WAIT_HEADER)) + HOP_S
        try:
            status, raw, ctype, kept = await asyncio.to_thread(
                forward, upstream, request.method, full, body, token, wait, headers
            )
        except AgentUnreachable as e:
            return JSONResponse({"error": error_json(e)}, status_code=502)
        return Response(raw, status_code=status, media_type=ctype or None, headers=kept)

    @app.websocket("/{path:path}")
    async def ws(socket: WebSocket, path: str) -> None:
        from websockets.asyncio.client import connect

        full = "/" + path
        if not full.startswith(prefix) or ".." in full:
            await socket.close(code=4403, reason="not this attempt's")
            return
        try:
            up = await connect(
                upstream.url.replace("http", "ws", 1) + full,
                additional_headers={"Authorization": f"Bearer {token}"},
                open_timeout=15,
                max_size=None,
            )
        except Exception as e:
            await socket.close(code=4502, reason=f"coordinator: {e}"[:120])
            return
        await socket.accept()

        async def down() -> None:
            async for msg in up:
                await socket.send_text(msg if isinstance(msg, str) else msg.decode())

        async def up_() -> None:
            while True:
                await up.send(await socket.receive_bytes())

        tasks = [asyncio.create_task(down()), asyncio.create_task(up_())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except Exception:
            pass
        finally:
            for t in tasks:
                t.cancel()
            with contextlib.suppress(Exception):
                await up.close()
            with contextlib.suppress(Exception):
                await socket.close()

    return app


class Relay:
    """The relay for one attempt, on ``socket`` (a thread of the worker)."""

    def __init__(self, socket: Path, coordinator: str, attempt: str, token: str):
        import uvicorn

        self.socket = socket
        socket.parent.mkdir(parents=True, exist_ok=True)
        socket.unlink(missing_ok=True)
        self.server = uvicorn.Server(
            uvicorn.Config(
                relay_app(coordinator, attempt, token),
                uds=str(socket),
                log_level="warning",
                lifespan="off",
            )
        )
        self.thread = threading.Thread(target=self.server.run, name=f"relay-{attempt}", daemon=True)

    def start(self) -> Relay:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise OSError(f"the sandbox's relay didn't start on {self.socket}")
            time.sleep(0.02)
        self.socket.chmod(0o777)  # the sandbox's user: the worker's, or a sub-uid of it
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)
        with contextlib.suppress(OSError):
            self.socket.unlink()

    def __enter__(self) -> Relay:
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()
