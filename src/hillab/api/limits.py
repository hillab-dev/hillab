"""Request bodies, capped before any route reads them (decision 0027, section 3).

FastAPI reads and parses a JSON body before a route's dependencies run, so without a cap an
anonymous caller could make the coordinator hold any body in memory before refusing it. Over
TCP every body is capped at :data:`MAX_BODY` bytes, except the station proxy's artifact
uploads, which check their grant first, need a ``Content-Length`` and are streamed on, never
held (decision 0022, section 5).
"""

from __future__ import annotations

import json
import re
from typing import Any

MAX_BODY = 1 << 20  # 1 MiB: a submit, a registration with its stations
MAX_HOOK = 5 << 20  # a forge's push event: 5 MiB, as the deployment docs' proxies allow
# a CI job's JUnit results with their output and files, base64 (hillab import junit): the
# importer keeps a suite's files to 12 MiB, the CLI sends a suite at a time
MAX_IMPORT = 24 << 20

IMPORTS = "/imports/junit"
# the proxy's streamed uploads: /attempts|/leases/{grant}/stations/{station}/artifacts/{digest}
STREAMED = re.compile(r"^/(attempts|leases)/[^/]+/stations/[^/]+/artifacts/[^/]+$")


class BodyLimit:
    """ASGI middleware: 413 for a body over ``limit`` bytes, whether it says so in its
    ``Content-Length`` (refused before reading) or only by what it sends."""

    def __init__(self, app: Any, limit: int = MAX_BODY) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or STREAMED.match(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        path = scope.get("path")
        limit = MAX_HOOK if path == "/hooks" else MAX_IMPORT if path == IMPORTS else self.limit
        length = dict(scope.get("headers") or []).get(b"content-length")
        if length is not None:
            try:
                n = int(length)
            except ValueError:
                await _reply(send, 400, "bad_request", "Content-Length isn't a number")
                return
            if n > limit:
                await _reply(send, 413, "too_large", _message(limit))
                return
        got = 0
        over = False
        replied = False

        async def counted() -> Any:
            # past the cap the body ends there (never held), and the answer becomes a 413
            nonlocal got, over
            if over:
                return {"type": "http.request", "body": b"", "more_body": False}
            msg = await receive()
            if msg.get("type") == "http.request":
                got += len(msg.get("body", b""))
                if got > limit:
                    over = True
                    return {"type": "http.request", "body": b"", "more_body": False}
            return msg

        async def answer(msg: Any) -> None:
            nonlocal replied
            if not over:
                await send(msg)
            elif not replied:
                replied = True
                await _reply(send, 413, "too_large", _message(limit))

        await self.app(scope, counted, answer)


def _message(limit: int) -> str:
    return f"a request body may be at most {limit >> 10} KiB"


async def _reply(send: Any, status: int, code: str, message: str) -> None:
    body = json.dumps({"error": f"{code}: {message}"}).encode()  # the API's one error shape
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
