"""What the coordinator's and the agent's HTTP servers share."""

from __future__ import annotations

from typing import Any

UNREAD_MAX = 64 * 1024  # a longer body that nobody read is a refused upload: answer at once


class ReadBeforeAnswer:
    """ASGI middleware: what a route left unread of a small request body is read before the answer.

    HTTP clients, ours included, send a request's headers and body apart. An answer sent between
    the two, by a route that doesn't need the body, closes the connection with the body still to
    come: the system then resets the connection, and a caller on Windows can lose the answer with
    it. A teardown or a cancel that worked then looks like a server that can't be reached.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or not _small_body(scope):
            await self.app(scope, receive, send)
            return
        whole = False

        async def read() -> Any:
            nonlocal whole
            msg = await receive()
            whole = msg["type"] != "http.request" or not msg.get("more_body", False)
            return msg

        async def answer(msg: Any) -> None:
            if msg["type"] == "http.response.start":
                unread = 0
                while not whole and unread <= UNREAD_MAX:
                    unread += len((await read()).get("body", b""))
            await send(msg)

        await self.app(scope, read, answer)


def _small_body(scope: Any) -> bool:
    """Has the request a body, and none it says is over :data:`UNREAD_MAX`?"""
    headers = dict(scope.get("headers") or [])
    length = headers.get(b"content-length")
    if length is None:
        return b"transfer-encoding" in headers
    return length.isdigit() and int(length) <= UNREAD_MAX
