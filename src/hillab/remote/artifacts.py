"""Artifacts sent to an agent, streamed and resumable (decision 0022, section 5).

An image goes to the agent's store by its SHA-256 digest. Nothing holds it in memory: the
client reads it from disk in chunks, a proxy passes the chunks on, and the agent appends them
to ``<digest>.part``, moving the file into place once its digest checks out.

* ``HEAD /artifacts/{digest}``: 200 when the agent has it; else 404 with ``Upload-Offset``,
  the bytes of a partial upload it holds (0 for none).
* ``PUT /artifacts/{digest}`` with ``Content-Range: bytes <start>-<end>/<total>`` sends the
  rest from ``start``, which must be the agent's offset (else 409 with ``Upload-Offset``).
  Without ``Content-Range`` the body is the whole file. ``bytes */<total>`` with an empty body
  finishes an upload whose bytes all arrived but which wasn't checked yet (its sender was cut
  off at the last byte).
* A partial upload is kept for :data:`PART_KEEP_S`. An upload fails when no bytes have moved
  for :data:`STALL_S`, not after a fixed time.
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import io
import re
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

CHUNK = 1 << 20
STALL_S = 60.0  # no bytes moved for this long: the upload fails (and resumes on retry)
PART_KEEP_S = 24 * 3600.0
RESUMES = 5  # attempts at one upload, each going on from where the last stopped
OFFSET_HEADER = "Upload-Offset"
_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)$")
_FINISH = re.compile(r"bytes \*/(\d+)$")


class UploadError(Exception):
    def __init__(self, status: int, message: str, offset: int | None = None):
        super().__init__(message)
        self.status = status
        self.offset = offset


def file_digest(path: Path) -> tuple[str, int]:
    """The file's sha256 and size, read in chunks."""
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def parse_range(header: str | None, length: int | None) -> tuple[int, int | None]:
    """``(start, total)`` from a ``Content-Range`` header; without one, the body is the whole
    file (``total`` is its length when known)."""
    if not header:
        return 0, length
    if fin := _FINISH.match(header.strip()):  # every byte is there: check and finish
        total = int(fin.group(1))
        return total, total
    m = _RANGE.match(header.strip())
    if not m:
        raise UploadError(400, f"bad Content-Range {header!r}: use bytes <start>-<end>/<total>")
    start, end, total = (int(x) for x in m.groups())
    if end < start or end >= total:
        raise UploadError(400, f"bad Content-Range {header!r}")
    return start, total


# ---------------------------------------------------------------------- the agent's store
class Store:
    """The agent's artifacts: ``<dir>/<aa>/<digest>``, partial uploads beside them."""

    def __init__(self, root: Path):
        self.root = root
        # one upload of a digest at a time; another waits for it (two attempts sending the same
        # image at once), then finds it complete or goes on from its offset
        self._locks: dict[str, tuple[asyncio.Lock, list[int]]] = {}  # digest -> (lock, [users])

    def path(self, digest: str) -> Path:
        return self.root / digest[:2] / digest

    def part(self, digest: str) -> Path:
        return self.path(digest).with_suffix(".part")

    def offset(self, digest: str) -> int | None:
        """None when complete; else the bytes of a partial upload (0 for none). Complete, it
        counts as used now: the sender won't send it, and is about to need it."""
        from hillab.build.artifacts import use

        if use(self.path(digest)):
            return None
        try:
            return self.part(digest).stat().st_size
        except FileNotFoundError:
            return 0

    def prune(self, now: float | None = None) -> None:
        """Partial uploads nobody came back for."""
        cutoff = (now or time.time()) - PART_KEEP_S
        for p in self.root.glob("*/*.part"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
            except FileNotFoundError:
                pass

    async def receive(
        self,
        digest: str,
        start: int,
        total: int | None,
        chunks: AsyncIterator[bytes],
    ) -> int | None:
        """Append ``chunks`` at ``start``; None once the artifact is complete and checked,
        else the offset the next request must start at (the sender stopped early)."""
        lock, users = self._locks.setdefault(digest, (asyncio.Lock(), [0]))
        users[0] += 1
        try:
            async with lock:
                return await self._receive(digest, start, total, chunks)
        finally:
            users[0] -= 1
            if not users[0]:
                self._locks.pop(digest, None)

    async def _receive(
        self,
        digest: str,
        start: int,
        total: int | None,
        chunks: AsyncIterator[bytes],
    ) -> int | None:
        if self.path(digest).exists():
            # another upload of it finished while this one waited: read this body anyway, or
            # the connection is reset under the sender and it can't tell this answer (found
            # on the bench, M6: two attempts sending one image to one worker)
            await _drain(chunks)
            return None
        part = self.part(digest)
        part.parent.mkdir(parents=True, exist_ok=True)
        have = part.stat().st_size if part.exists() else 0
        if total is not None and have > total:  # a part longer than the file: start over
            part.unlink(missing_ok=True)
            have = 0
        if start != have:
            await _drain(chunks)
            raise UploadError(
                409, f"artifact {digest[:12]}: resume from byte {have}, not {start}", have
            )
        from starlette.requests import ClientDisconnect

        cut = False
        with open(part, "ab") as f:
            try:
                it = chunks.__aiter__()
                while True:
                    try:  # a sender gone quiet frees the digest's lock after STALL_S
                        chunk = await asyncio.wait_for(it.__anext__(), STALL_S)
                    except StopAsyncIteration:
                        break
                    f.write(chunk)
                    if total is not None and f.tell() > total:
                        f.close()
                        part.unlink(missing_ok=True)
                        raise UploadError(400, "more bytes than Content-Range's total")
            except (ClientDisconnect, ConnectionError, TimeoutError):  # keep it, for a resume
                cut = True
            if not f.closed:
                f.flush()
            size = f.tell() if not f.closed else 0
        if total is None and cut:
            return size
        if total is not None and size < total:
            return size
        got = await asyncio.to_thread(_digest_of, part)
        if got != digest:
            part.unlink(missing_ok=True)
            raise UploadError(400, "content doesn't match its sha256")
        part.replace(self.path(digest))
        return None


async def _drain(chunks: AsyncIterator[bytes]) -> None:
    """Read a body this store doesn't need, so its answer reaches the sender (a sender gone
    quiet is let go after STALL_S)."""
    from starlette.requests import ClientDisconnect

    it = chunks.__aiter__()
    try:
        while True:
            await asyncio.wait_for(it.__anext__(), STALL_S)
    except (StopAsyncIteration, ClientDisconnect, ConnectionError, TimeoutError):
        pass


def _digest_of(path: Path) -> str:
    return file_digest(path)[0]


# ---------------------------------------------------------------------- the client
def upload(client: Any, path: Path, token: str | None) -> str:
    """Send ``path`` to the agent ``client`` reaches (an ``AgentClient``) unless it has it,
    resuming a partial upload; returns the digest."""
    from hillab.remote.protocol import AgentUnreachable
    from hillab.station.drivers.base import DriverError

    digest, size = file_digest(path)
    last: Exception | None = None
    for _ in range(RESUMES):
        have = client.artifact_offset(digest, token)
        if have is None:
            return digest
        if have > size:  # not this file's: the agent starts it over
            have = 0
        headers = {"Content-Type": "application/octet-stream", "Content-Length": str(size - have)}
        if size and have == size:  # all there, not yet checked: ask the agent to finish it
            headers["Content-Range"] = f"bytes */{size}"
        elif size:
            headers["Content-Range"] = f"bytes {have}-{size - 1}/{size}"
        try:
            with open(path, "rb") as f:
                f.seek(have)
                client.request(
                    "PUT",
                    f"/artifacts/{digest}",
                    token=token,
                    raw=f,
                    headers=headers,
                    timeout=STALL_S,
                )
            if client.artifact_offset(digest, token) is None:
                return digest
        except AgentUnreachable as e:  # the link dropped mid-upload: go on from where it got
            last = e
        except DriverError as e:
            if getattr(e, "http_status", None) != 409:  # 409: start again from its offset
                raise
            last = e
    raise last or AgentUnreachable(f"upload of {path.name} made no progress")


# ---------------------------------------------------------------------- a proxy's forwarding
class BodyReader(io.RawIOBase):
    """A request body arriving on an event loop, read from a worker thread: what a proxy
    hands to ``urllib`` to stream a PUT on without holding it."""

    def __init__(self, chunks: AsyncIterator[bytes], loop: asyncio.AbstractEventLoop):
        self._chunks = chunks
        self._loop = loop
        self._buf = b""
        self._done = False
        self.count = 0

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        while not self._buf and not self._done:
            fut = asyncio.run_coroutine_threadsafe(_next(self._chunks), self._loop)
            try:
                chunk = fut.result(STALL_S)
            except TimeoutError:  # the sender went quiet: drop the upload (it resumes)
                fut.cancel()
                raise ConnectionError(f"upload stalled: no bytes for {STALL_S:g}s") from None
            if chunk is None:
                self._done = True
            else:
                self._buf = chunk
        n = min(len(b), len(self._buf))
        b[:n] = self._buf[:n]
        self._buf = self._buf[n:]
        self.count += n
        return n


async def _next(chunks: AsyncIterator[bytes]) -> bytes | None:
    try:
        while True:
            chunk = await chunks.__anext__()
            if chunk:
                return chunk
    except StopAsyncIteration:
        return None


def forward(
    agent: Any,
    method: str,
    path: str,
    body: bytes | io.RawIOBase | None,
    token: str,
    timeout: float,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes, str, dict[str, str]]:
    """One call to the agent (or a coordinator): ``(status, body, content type, headers)``;
    AgentUnreachable if it can't be reached. Its errors pass through as they are. ``body`` may
    be a stream (with a ``Content-Length`` in ``headers``)."""
    from hillab.remote.protocol import AgentUnreachable

    sent = {"Authorization": f"Bearer {token}", **(headers or {})}
    if isinstance(body, bytes) and method != "PUT":
        sent.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(
        agent.url.rstrip("/") + path, data=body, headers=sent, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers.get("content-type", ""), _kept(resp)
    except urllib.error.HTTPError as e:
        try:
            data = e.read()
        except (OSError, http.client.HTTPException):  # the agent closed after its status line
            data = b""
        ctype = e.headers.get("content-type", "") if data else ""
        return e.code, data, ctype, _kept(e)
    except (TimeoutError, urllib.error.URLError, OSError) as e:
        who = getattr(agent, "label", None) or f"agent {agent.name}, from the coordinator,"
        raise AgentUnreachable(f"{who} unreachable: {getattr(e, 'reason', e)}") from None


def _kept(resp: Any) -> dict[str, str]:
    """The response headers a proxy passes back."""
    v = resp.headers.get(OFFSET_HEADER) if resp.headers is not None else None
    return {OFFSET_HEADER: v} if v is not None else {}
