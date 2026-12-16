"""The station proxy's call to an agent (remote/artifacts.forward, decision 0022)."""

from __future__ import annotations

import json
import socket
import struct
import threading
import time
from types import SimpleNamespace

from jigworks.remote.artifacts import forward


def test_an_agents_refusal_stands_when_it_closes_before_its_body_is_read():
    """An agent that sends 403 and resets the connection: the caller still gets 403, never an
    error of the proxy's own (a 500 that hid the refusal, seen in test_fork_pr_kit)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def agent() -> None:
        conn, _ = srv.accept()
        conn.recv(65536)
        conn.sendall(
            b"HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\n"
            b'Content-Length: 1000\r\n\r\n{"error"'
        )
        # once the caller has the status line and waits for the body (a reset that comes first
        # can drop unread bytes on Linux, status line and all: a different failure)
        time.sleep(0.5)
        # a reset, not a clean close: SO_LINGER with a zero timeout
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        conn.close()

    t = threading.Thread(target=agent, daemon=True)
    t.start()
    port = srv.getsockname()[1]
    a = SimpleNamespace(url=f"http://127.0.0.1:{port}", name="a1", label=None)
    status, body, ctype, _ = forward(a, "POST", "/stations/x/power", b"{}", "tok", 5)
    t.join(5)
    srv.close()
    assert status == 403
    assert body == b"" and ctype == ""


def test_the_station_proxy_reads_a_refused_requests_body():
    """A refusal is sent once the request's body is read: a socket closed with a body unread
    is reset, and the reset lost the refusal's code (``not_leased``) on the way back."""
    import asyncio

    from fastapi import FastAPI

    from jigworks.remote.grants import Grants
    from jigworks.remote.proxy import add_station_proxy

    app = FastAPI()
    add_station_proxy(app, lambda: Grants())
    body = json.dumps({"station": "lab/s1", "holder": "x"}).encode()
    pending = [{"type": "http.request", "body": body, "more_body": False}]
    sent: list[dict] = []

    async def receive() -> dict:
        if pending:
            return pending.pop()
        await asyncio.sleep(3600)  # never: the app has the whole body
        return {}

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/attempts/r_1-j_1-1/stations/lab~s1/leases",
        "raw_path": b"/attempts/r_1-j_1-1/stations/lab~s1/leases",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"authorization", b"Bearer nope"), (b"content-type", b"application/json")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 80),
    }
    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert 400 <= start["status"] < 500  # refused: the attempt has no grant here
    assert pending == []  # the body was read before the refusal went out
