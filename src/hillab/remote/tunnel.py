"""Agents that dial out (decision D39): one WebSocket from the agent to the coordinator.

The coordinator talks to an agent as it always has (D18: HTTP per driver call, a WebSocket per
console), at a URL. For an agent that dials out, that URL is a port on the coordinator's
localhost, and every connection made to it is carried over the agent's WebSocket to the agent's
own API, which listens on the bench host's localhost only. Nothing listens on the bench host's
network, and the messages don't change: only the transport turns around.

Over the WebSocket, binary messages carry streams: a 5-byte header (kind, stream id) and data.
The coordinator opens a stream for each connection it accepts (``OPEN``); either side sends
``DATA``, then ``EOF`` when its side has nothing more to send; ``CLOSE`` aborts a stream.

``PING`` (protocol 3): the coordinator sends one every ``link.PING_S`` with a sequence number
in the stream id's place; the agent answers ``PONG`` with the same number at once. The echoes
give the link's RTT, jitter and loss (``remote/link.py``, decision 0022).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import struct
import threading
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import WebSocket  # at module level: FastAPI resolves the route's annotations here

log = logging.getLogger(__name__)

OPEN, DATA, EOF, CLOSE, PING, PONG = 1, 2, 3, 4, 5, 6
HEADER = struct.Struct(">BI")
CHUNK = 64 * 1024
QUEUE = 64  # chunks buffered per stream before the tunnel waits for that stream's reader
# Both ends ping: a tunnel that stalls (a pulled cable: nothing arrives, nothing is closed) is
# closed within PING_S + PING_TIMEOUT_S, inside the lost-agent limit (LOST_S, 15 s), and every
# connection through it fails at once instead of waiting out its own timeout.
PING_S = 5.0
PING_TIMEOUT_S = 10.0
BACKOFF_S = (0.5, 10.0)  # the agent's reconnect delay: first, longest

Send = Callable[[bytes], Awaitable[None]]


def frame(kind: int, sid: int, data: bytes = b"") -> bytes:
    return HEADER.pack(kind, sid) + data


class Stream:
    """One connection carried by the tunnel, between a local socket and the far side."""

    def __init__(self, sid: int, mux: Mux):
        self.sid, self.mux = sid, mux
        self.inbound: asyncio.Queue[bytes | None] = asyncio.Queue(QUEUE)
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._done = {"out": False, "in": False}
        self.closed = False

    def start(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        self._tasks = [
            asyncio.create_task(self._out(reader)),
            asyncio.create_task(self._in(writer)),
        ]

    async def _out(self, reader: asyncio.StreamReader) -> None:
        """The local socket to the far side."""
        try:
            while data := await reader.read(CHUNK):
                await self.mux.send(DATA, self.sid, data)
            await self.mux.send(EOF, self.sid)
        except Exception:
            self.abort(notify=True)
            return
        self._finish("out")

    async def _in(self, writer: asyncio.StreamWriter) -> None:
        """The far side to the local socket."""
        try:
            while (data := await self.inbound.get()) is not None:
                writer.write(data)
                await writer.drain()
            if writer.can_write_eof():
                writer.write_eof()
        except Exception:
            self.abort(notify=True)
            return
        self._finish("in")

    def _finish(self, half: str) -> None:
        self._done[half] = True
        if all(self._done.values()):
            self.abort()

    def abort(self, notify: bool = False) -> None:
        if self.closed:
            return
        self.closed = True
        self.mux.streams.pop(self.sid, None)
        me = asyncio.current_task()
        for t in self._tasks:
            if t is not me:
                t.cancel()
        if self._writer is not None:
            with contextlib.suppress(Exception):
                self._writer.close()
        if notify:
            self.mux.spawn(self.mux.send(CLOSE, self.sid))


class Mux:
    """One end of a tunnel: its streams, and the WebSocket's send side."""

    def __init__(self, send: Send):
        self._send = send
        self._lock = asyncio.Lock()
        self.streams: dict[int, Stream] = {}
        self._spawned: set[asyncio.Task[Any]] = set()
        self.on_pong: Callable[[int], None] | None = None

    async def send(self, kind: int, sid: int, data: bytes = b"") -> None:
        async with self._lock:
            await self._send(frame(kind, sid, data))

    def spawn(self, coro: Awaitable[Any]) -> None:
        async def quietly() -> None:
            with contextlib.suppress(Exception):
                await coro

        t = asyncio.create_task(quietly())
        self._spawned.add(t)
        t.add_done_callback(self._spawned.discard)

    async def dispatch(self, msg: bytes) -> None:
        if len(msg) < HEADER.size:
            return
        kind, sid = HEADER.unpack_from(msg)
        if kind == PING:  # echoed at once: its time is the link's
            await self.send(PONG, sid)
            return
        if kind == PONG:
            if self.on_pong is not None:
                self.on_pong(sid)
            return
        if kind == OPEN:
            self.on_open(sid)
            return
        st = self.streams.get(sid)
        if st is None:
            if kind != CLOSE:
                await self.send(CLOSE, sid)
            return
        if kind == DATA:
            await st.inbound.put(msg[HEADER.size :])
        elif kind == EOF:
            await st.inbound.put(None)
        elif kind == CLOSE:
            st.abort()

    def on_open(self, sid: int) -> None:  # only the agent's side accepts streams
        self.spawn(self.send(CLOSE, sid))

    def close_all(self) -> None:
        for st in list(self.streams.values()):
            st.abort()


# ------------------------------------------------------------------ the coordinator's side
class _Endpoint:
    """An agent's port on the coordinator's localhost; kept across the agent's reconnects."""

    def __init__(self, name: str):
        from hillab.remote.link import LinkStats

        self.name = name
        self.link = LinkStats()  # across reconnects: a dropped tunnel's pings count as lost
        self.port = 0
        self.mux: Mux | None = None
        self._close_ws: Callable[[], Awaitable[None]] | None = None
        self._server: asyncio.Server | None = None
        self._ids = itertools.count(1)
        self._loop: asyncio.AbstractEventLoop | None = None  # the one that serves its WebSocket

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        mux = self.mux
        if mux is None:  # the agent isn't connected: the caller sees a refused request
            writer.close()
            return
        sid = next(self._ids)
        st = Stream(sid, mux)
        mux.streams[sid] = st
        try:
            await mux.send(OPEN, sid)
        except Exception:
            st.abort()
            return
        st.start(reader, writer)

    async def serve(
        self,
        send: Send,
        recv: Callable[[], Awaitable[bytes | None]],
        close: Callable[[], Awaitable[None]],
    ) -> None:
        self._loop = asyncio.get_running_loop()
        old = self._close_ws
        if self.mux is not None:
            self.mux.close_all()
        if old is not None:
            with contextlib.suppress(Exception):
                await old()
        mux = self.mux = Mux(send)
        mux.on_pong = self.link.echoed
        self._close_ws = close
        log.info("agent %s: tunnel connected (%s)", self.name, self.url)
        pinger = asyncio.create_task(self._ping(mux))
        try:
            while (msg := await recv()) is not None:
                await mux.dispatch(msg)
        finally:
            pinger.cancel()
            if self.mux is mux:
                self.mux, self._close_ws = None, None
                log.info("agent %s: tunnel closed", self.name)
            mux.close_all()

    def drop(self) -> None:
        """End the tunnel, from any thread."""
        if self._loop is None:
            return

        async def end() -> None:
            mux, close = self.mux, self._close_ws
            self.mux, self._close_ws = None, None  # refused from now, however slow the close is
            if mux is not None:
                mux.close_all()
            if close is not None:
                with contextlib.suppress(Exception):
                    await close()

        coro = end()
        try:
            asyncio.run_coroutine_threadsafe(coro, self._loop)
        except RuntimeError:  # the listener stopped, and its tunnels with it
            coro.close()

    async def _ping(self, mux: Mux) -> None:
        from hillab.remote.link import PING_S

        while True:
            seq = self.link.sent()
            try:
                await mux.send(PING, seq & 0xFFFFFFFF)
            except Exception:
                return
            await asyncio.sleep(PING_S)

    def close(self) -> None:
        if self._server is not None:
            self._server.close()
        if self.mux is not None:
            self.mux.close_all()


class TunnelHub:
    """The coordinator's end of every agent's tunnel."""

    def __init__(self) -> None:
        self._endpoints: dict[str, _Endpoint] = {}
        self._lock = asyncio.Lock()

    def url(self, name: str) -> str | None:
        """The agent's URL on this host while its tunnel is connected, else None."""
        ep = self._endpoints.get(name)
        return ep.url if ep is not None and ep.mux is not None else None

    def link(self, name: str) -> Any:
        """The agent's ``LinkStats``; None for an agent that never dialed out (its link isn't
        measured)."""
        ep = self._endpoints.get(name)
        return ep.link if ep is not None else None

    async def serve(
        self,
        name: str,
        send: Send,
        recv: Callable[[], Awaitable[bytes | None]],
        close: Callable[[], Awaitable[None]],
    ) -> None:
        """Carry an agent's streams until its WebSocket ends (a newer one replaces it)."""
        async with self._lock:
            ep = self._endpoints.get(name)
            if ep is None:
                ep = _Endpoint(name)
                await ep.start()
                self._endpoints[name] = ep
        await ep.serve(send, recv, close)

    def drop(self, name: str) -> None:
        """End the agent's tunnel, if it has one (its token was revoked or has expired)."""
        ep = self._endpoints.get(name)
        if ep is not None:
            ep.drop()

    def close(self) -> None:
        for ep in self._endpoints.values():
            ep.close()


def add_tunnel_route(
    app: Any, hub: Callable[[], TunnelHub], authorize: Callable[[Any], str | None]
) -> None:
    """``/agents/{name}/tunnel`` on a FastAPI app. ``hub()`` is looked up per connection;
    ``authorize(websocket)`` returns why a connection is refused, or None."""
    from hillab.remote.registry import NAME

    @app.websocket("/agents/{name}/tunnel")
    async def tunnel(websocket: WebSocket, name: str) -> None:
        why = authorize(websocket)
        if why is None and not NAME.match(name):
            why = f"bad agent name {name!r}"
        if why is not None:
            await websocket.close(code=1008, reason=why[:120])
            return
        await websocket.accept()

        async def recv() -> bytes | None:
            while True:
                m = await websocket.receive()
                if m["type"] == "websocket.disconnect":
                    return None
                if m.get("bytes") is not None:
                    return m["bytes"]

        async def close() -> None:
            await websocket.close()

        with contextlib.suppress(Exception):
            await hub().serve(name, websocket.send_bytes, recv, close)


# ------------------------------------------------------------------------ the agent's side
class _AgentMux(Mux):
    def __init__(self, send: Send, local_port: int):
        super().__init__(send)
        self.local_port = local_port

    def on_open(self, sid: int) -> None:
        st = Stream(sid, self)
        self.streams[sid] = st  # data may arrive before the local connection is up

        async def connect() -> None:
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", self.local_port)
            except OSError:
                st.abort(notify=True)
                return
            if st.closed:
                writer.close()
                return
            st.start(reader, writer)

        self.spawn(connect())


class DialOut:
    """The agent's tunnel to its coordinator, reconnecting until stopped."""

    def __init__(self, coordinator: str, name: str, token: str, local_port: int):
        base = coordinator.rstrip("/")
        self.url = base.replace("http", "ws", 1) + f"/agents/{name}/tunnel"
        self.name, self.token, self.local_port = name, token, local_port
        self.connected = threading.Event()
        self._stop = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ws: Any = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=lambda: asyncio.run(self._main()), name="tunnel", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        loop, ws = self._loop, self._ws
        if loop is not None and ws is not None:
            with contextlib.suppress(RuntimeError):
                asyncio.run_coroutine_threadsafe(ws.close(), loop)
        if self._thread is not None:
            self._thread.join(timeout=5)

    async def _main(self) -> None:
        from websockets.asyncio.client import connect

        self._loop = asyncio.get_running_loop()
        delay, ok_before = BACKOFF_S[0], None
        while not self._stop.is_set():
            mux: _AgentMux | None = None
            try:
                async with connect(
                    self.url,
                    additional_headers={"Authorization": f"Bearer {self.token}"},
                    open_timeout=15,
                    ping_interval=PING_S,
                    ping_timeout=PING_TIMEOUT_S,
                    max_size=None,
                ) as ws:
                    self._ws = ws
                    mux = _AgentMux(ws.send, self.local_port)
                    self.connected.set()
                    delay = BACKOFF_S[0]
                    if ok_before is not True:
                        log.info("tunnel to %s connected", self.url)
                    ok_before = True
                    async for msg in ws:
                        if isinstance(msg, bytes):
                            await mux.dispatch(msg)
                if not self._stop.is_set():  # closed by the coordinator (a restart, say)
                    log.warning("tunnel to %s closed (reconnecting)", self.url)
                    ok_before = False
            except Exception as e:
                if ok_before is not False:
                    log.warning("tunnel to %s: %s (reconnecting)", self.url, e)
                ok_before = False
            finally:
                self._ws = None
                self.connected.clear()
                if mux is not None:
                    mux.close_all()
            if self._stop.is_set():
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, BACKOFF_S[1])
