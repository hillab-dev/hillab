"""The coordinator's side of a remote station (D20): the same handle a test gets locally.

:func:`open_remote_station` leases the station from its agent and returns a
:class:`~hillab.station.handle.StationHandle` whose nodes call the agent over HTTP and whose
consoles stream over a WebSocket. ``expect`` runs here, on the coordinator's copy of the console.
A heartbeat thread keeps the lease; if the agent can't be reached for
:data:`~hillab.remote.protocol.LOST_S`, every console and pending call fails with
``agent_unreachable`` (a station diagnosis), never a test failure.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hillab.remote import protocol
from hillab.remote.protocol import AgentUnreachable, raise_error
from hillab.remote.waits import (
    OP_S,
    WAIT_HEADER,
    canary_wait,
    flash_wait,
    lease_wait,
    teardown_wait,
)
from hillab.station.drivers import instrument_role
from hillab.station.drivers.base import (
    ActionLog,
    Console,
    DriverError,
    ExpectTimeout,
    FlashImage,
)
from hillab.station.handle import Consoles, StationHandle, console_log
from hillab.station.inventory import AgentRef, Device, Station
from hillab.util.hosttime import HostTime, on_clock

# Console replay delay (D20): absorbs this much network jitter. HILLAB_CONSOLE_PLAYOUT_S tunes it.
PLAYOUT_S = float(os.environ.get("HILLAB_CONSOLE_PLAYOUT_S") or 0.25)


UNIX_SCHEME = "http+unix://"  # http+unix://<socket path, %-quoted>/<path prefix>


def unix_url(socket_path: str | Path, prefix: str = "") -> str:
    """A URL for HTTP over a Unix socket: the daemon's, for an attempt's station proxy."""
    from urllib.parse import quote

    return UNIX_SCHEME + quote(str(socket_path), safe="") + prefix


def split_unix_url(url: str) -> tuple[str, str] | None:
    """(socket path, path prefix) of a :func:`unix_url`; None for any other URL."""
    from urllib.parse import unquote

    if not url.startswith(UNIX_SCHEME):
        return None
    rest = url[len(UNIX_SCHEME) :]
    sock, _, prefix = rest.partition("/")
    return unquote(sock), "/" + prefix if prefix else ""


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        import socket

        if not hasattr(socket, "AF_UNIX"):  # Windows' Python: there's no local daemon (D71)
            raise FileNotFoundError(self._path)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def _unix_request(
    sock: str, method: str, path: str, data: Any, headers: dict[str, str], timeout: float
) -> bytes:
    """One request over a Unix socket, failing as urllib would (HTTPError, OSError)."""
    conn = _UnixConnection(sock, timeout)
    try:
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
    finally:
        conn.close()
    if resp.status >= 400:
        raise urllib.error.HTTPError(path, resp.status, resp.reason, resp.headers, io.BytesIO(body))
    return body


class AgentClient:
    def __init__(self, ref: AgentRef, timeout: float = 15.0):
        self.ref = ref
        self.base = ref.url.rstrip("/")
        self.timeout = timeout
        self.unix = split_unix_url(self.base)  # (socket, prefix): through the daemon's proxy

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        token: str | None = None,
        raw: Any = None,
        timeout: float | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """``raw``: bytes, or a file to stream (give its ``Content-Length`` in ``headers``)."""
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        headers = {"Authorization": f"Bearer {token or self.ref.resolved_key()}", **(headers or {})}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            if self.unix is not None:
                sock, prefix = self.unix
                text = _unix_request(
                    sock, method, prefix + path, data, headers, timeout or self.timeout
                )
                return json.loads(text) if text else None
            req = urllib.request.Request(
                self.base + path, data=data, headers=headers, method=method
            )
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                text = resp.read()
                return json.loads(text) if text else None
        except urllib.error.HTTPError as e:
            if method == "HEAD":
                return e.code
            try:
                err = json.loads(e.read()).get("error") or {}
            except ValueError:
                err = {}
            if e.code == 410:
                raise DriverError(
                    f"agent {self.ref.name}: {err.get('message', 'lease gone')}",
                    code="lease_revoked",
                ) from None
            if err.get("type"):
                raise_error(err, self.ref.name)
            failed = DriverError(
                f"agent {self.ref.name}: HTTP {e.code} on {path}: {err.get('message', '')}",
                code="agent_error",
            )
            failed.http_status = e.code  # type: ignore[attr-defined]  # an upload resumes on 409
            raise failed from None
        except (TimeoutError, urllib.error.URLError, OSError, http.client.HTTPException) as e:
            # HTTPException: the connection dropped mid-response (IncompleteRead, a bad status
            # line), as when an agent restarts: the link's fault, like a refused connection
            reason = getattr(e, "reason", e)
            raise AgentUnreachable(
                f"agent {self.ref.name} at {self.base} unreachable: {reason}"
            ) from None

    def has(self, digest: str, token: str) -> bool:
        return self.artifact_offset(digest, token) is None

    def artifact_offset(self, digest: str, token: str | None) -> int | None:
        """None when the agent has the artifact; else the bytes of a partial upload it holds
        (decision 0022, section 5)."""
        from hillab.remote.artifacts import OFFSET_HEADER

        headers = {"Authorization": f"Bearer {token or self.ref.resolved_key()}"}
        try:
            if self.unix is not None:
                sock, prefix = self.unix
                _unix_request(sock, "HEAD", prefix + f"/artifacts/{digest}", None, headers, 60)
            else:
                req = urllib.request.Request(
                    self.base + f"/artifacts/{digest}", headers=headers, method="HEAD"
                )
                with urllib.request.urlopen(req, timeout=60):
                    pass
            return None
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise DriverError(
                    f"agent {self.ref.name}: HTTP {e.code} asking for artifact {digest[:12]}",
                    code="agent_error",
                ) from None
            return int(e.headers.get(OFFSET_HEADER) or 0)
        except (TimeoutError, urllib.error.URLError, OSError) as e:
            raise AgentUnreachable(
                f"agent {self.ref.name} at {self.base} unreachable: {getattr(e, 'reason', e)}"
            ) from None

    def info(self) -> dict[str, Any]:
        return self.request("GET", "/info")


SLOW_HEARTBEAT_S = 2.0  # a heartbeat answered slower than this means the link stalled
PROBE_TIMEOUT_S = 3.0  # asking the agent after an expect timed out


class _Lease:
    """A lease on the agent plus the heartbeat that keeps it."""

    def __init__(self, client: AgentClient, station: Station, holder: str):
        self.client = client
        self._end_wait = teardown_wait(station)
        r = client.request(
            "POST",
            "/leases",
            {"station": station.qualified_id, "holder": holder},
            timeout=lease_wait(station),
        )
        self.id: str = r["lease_id"]
        self.token: str = r["token"]
        # Whose clock its times are on. An agent that doesn't say (before 0.20) counts as a clock
        # of its own.
        self.clock: str = r.get("clock") or f"agent:{client.ref.name}"
        self.host = f"agent {client.ref.name}"
        self.lost: AgentUnreachable | None = None
        self.on_lost: list[Callable[[AgentUnreachable], None]] = []
        self._stop = threading.Event()
        self._last_ok = time.monotonic()
        # last time a heartbeat failed or crawled: the link, not the board, was in trouble
        self._trouble_at: float | None = None
        self._thread = threading.Thread(target=self._beat, name=f"heartbeat-{self.id}", daemon=True)
        self._thread.start()

    def _beat(self) -> None:
        while not self._stop.wait(protocol.HEARTBEAT_S / 2):
            try:
                self._heartbeat(protocol.HEARTBEAT_S)
            except AgentUnreachable as e:
                if time.monotonic() - self._last_ok > protocol.LOST_S:
                    self._lose(
                        AgentUnreachable(
                            f"{e} for {protocol.LOST_S:g}s: the agent tears the station down"
                        )
                    )
                    return
            except DriverError as e:  # 410: the agent ended the lease (expired, agent restarted)
                self._lose(AgentUnreachable(f"agent {self.client.ref.name}: {e}"))
                return

    def _heartbeat(self, timeout: float) -> None:
        t0 = time.monotonic()
        try:
            self.client.request(
                "POST", f"/leases/{self.id}/heartbeat", {}, token=self.token, timeout=timeout
            )
        except AgentUnreachable:
            self._trouble_at = time.monotonic()
            raise
        now = time.monotonic()
        if now - t0 > SLOW_HEARTBEAT_S:
            self._trouble_at = now  # answered, but late: the link stalled
        self._last_ok = now

    def link_trouble(self, since: float) -> AgentUnreachable | None:
        """Was the link to the agent down or stalled at any point since ``since``?

        Asked when a console ``expect`` times out: a network outage shorter than ``LOST_S``
        doesn't lose the lease, but it does hold up the console, and that must not read as the
        firmware going quiet. Checks the heartbeats seen since then, and asks the agent now.
        """
        if self.lost is not None:
            return self.lost
        if self._trouble_at is not None and self._trouble_at >= since:
            return AgentUnreachable(f"the link to agent {self.client.ref.name} stalled")
        try:
            self._heartbeat(min(PROBE_TIMEOUT_S, protocol.HEARTBEAT_S))
        except AgentUnreachable as e:
            return e
        except DriverError:
            return None  # the agent answered (the lease's fate is the heartbeat thread's call)
        if self._trouble_at is not None and self._trouble_at >= since:
            return AgentUnreachable(f"the link to agent {self.client.ref.name} is slow")
        return None

    def time(self, at: float) -> HostTime:
        """A driver's time on the agent's clock."""
        return HostTime(at, self.clock, self.host, at=at)

    def _lose(self, err: AgentUnreachable) -> None:
        if self.lost is None:
            self.lost = err
            for cb in list(self.on_lost):
                cb(err)

    def call(self, path: str, body: Any = None, timeout: float = OP_S) -> Any:
        """A node operation; fails as soon as the lease is lost instead of waiting out a timeout."""
        if self.lost is not None:
            raise self.lost
        box: dict[str, Any] = {}
        done = threading.Event()

        def run() -> None:
            try:
                box["r"] = self.client.request(
                    "POST",
                    f"/leases/{self.id}/{path}",
                    body or {},
                    token=self.token,
                    timeout=timeout,
                    headers={WAIT_HEADER: f"{timeout:g}"},  # for the proxies between
                )
            except BaseException as e:
                box["e"] = e
            finally:
                done.set()

        threading.Thread(target=run, daemon=True).start()
        while not done.wait(0.2):
            if self.lost is not None:
                raise self.lost
        if "e" in box:
            raise box["e"]
        return (box.get("r") or {}).get("result")

    def end(self) -> dict[str, Any] | None:
        self._stop.set()
        if self.lost is not None:
            return None
        try:
            return self.client.request(
                "POST", f"/leases/{self.id}/end", {}, token=self.token, timeout=self._end_wait
            )
        except DriverError:
            return None  # unreachable or already gone: the agent tears down on its own


class Playout:
    """Delivers console chunks with the spacing they had on the bench host (D20).

    Each chunk carries the agent's arrival time. The first one fixes the offset between the two
    clocks; each chunk is then delivered ``delay`` seconds after its agent time plus that offset. Network jitter below ``delay`` disappears, so a test
    timing two console lines with ``t.clock()`` measures the board, not the Wi-Fi.
    """

    def __init__(
        self, deliver: Callable[[str, Any], None], delay: float, clock: str = "", host: str = ""
    ):
        self.deliver = deliver
        self.clock, self.host = clock, host  # the agent's
        self.delay = delay
        self._offset: float | None = None
        self._last_due = 0.0
        self.delivering: float | None = None  # the due time of the item being delivered
        self._q: queue.Queue[tuple[float, str, Any] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="console-playout", daemon=True)
        self._thread.start()

    def push(self, kind: str, payload: Any, at: float | None = None) -> None:
        now = time.monotonic()
        if at is None:
            due = now  # the backlog, or an event without a time: as soon as possible
        else:
            if self._offset is None:
                # Fixed for the life of the stream: re-estimating it (say, from the fastest chunk
                # so far) moves delivery times whenever latency changes, which bunches lines
                # together. A later, faster chunk just waits longer.
                self._offset = now - at
            due = at + self._offset + self.delay
        due = max(due, self._last_due)  # never reorder
        self._last_due = due
        self._q.put((self._stamp(due, at), kind, payload))

    def _stamp(self, due: float, at: float | None) -> HostTime:
        return HostTime(due, self.clock, self.host, at=at, local=True)

    def local_time(self, at: float | None) -> float | None:
        """An agent time on the delivery timeline (fixing the clocks' offset if nothing has)."""
        if at is None:
            return None
        if self._offset is None:
            self._offset = time.monotonic() - at
        return self._stamp(at + self._offset + self.delay, at)

    def close(self) -> None:
        self._q.put(None)

    def flush(self) -> None:
        """Deliver everything received so far, now (before a ``mark()``)."""
        done = threading.Event()
        self._hurry = True
        self._q.put((0.0, "flushed", done))
        done.wait(5)
        self._hurry = False

    _hurry = False

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            due, kind, payload = item
            if kind == "flushed":
                payload.set()
                continue
            while not self._hurry and (wait := due - time.monotonic()) > 0:
                time.sleep(min(wait, 0.01))
            self.delivering = due
            self.deliver(kind, payload)


# How long a console just opened waits for the agent to say what it is, which it does first: a
# round trip. An agent of an earlier release never says, and then it's the driver's name.
ABOUT_S = 2.0


class RemoteConsole(Console):
    """The coordinator's copy of a console on an agent."""

    name = "console"

    def __init__(
        self,
        lease: _Lease,
        role: str,
        log_path: Path | None,
        actions: ActionLog,
        driver: str = "console",
        console: str | None = None,  # a named one (decision 0045); None: the device's default
    ):
        super().__init__(log_path=log_path, actions=actions)
        self._driver = driver
        self._about: str | None = None  # what the agent said the console is
        self._heard = threading.Event()  # the agent's first message came
        self._lease = lease
        self._role = role
        self._ws: Any = None
        self._reader: threading.Thread | None = None
        self._stream = role if console is None else f"{role}/{console}"
        self.port = f"agent://{lease.client.ref.name}/{self._stream}"  # never a local path
        self._playout = Playout(self._deliver, PLAYOUT_S, lease.clock, lease.host)
        lease.on_lost.append(self._set_gone)
        # Silence since a command, judged on the agent's clock: output that left the board
        # before the command can reach us after it (a late boot banner), and must not count.
        self._writes = 0  # commands written to the stream
        self._acks: list[float] = []  # the agent's time each was sent, in order
        self._expect_from = 0  # the first command since the last expect began
        self._spoke_at: float | None = None  # the agent's time of the latest non-blank chunk

    def _open(self) -> None:
        from websockets.sync.client import connect, unix_connect

        client = self._lease.client
        path = f"/leases/{self._lease.id}/streams/console/{self._stream}"
        # through the station proxy the lease has no token of its own: the attempt's key
        headers = {"Authorization": f"Bearer {self._lease.token or client.ref.resolved_key()}"}
        try:
            self._stack = contextlib.ExitStack()
            if client.unix is not None:  # through the daemon's station proxy
                sock, prefix = client.unix
                ws = unix_connect(
                    sock,
                    "ws://localhost" + prefix + path,
                    additional_headers=headers,
                    open_timeout=15,
                    max_size=None,
                )
            else:
                ws = connect(
                    client.base.replace("http", "ws", 1) + path,
                    additional_headers=headers,
                    open_timeout=15,
                    max_size=None,
                )
            self._ws = self._stack.enter_context(ws)
        except Exception as e:
            raise AgentUnreachable(
                f"console of {self._stream} on agent {self._lease.client.ref.name}: {e}"
            ) from None
        self._reader = threading.Thread(
            target=self._read, name=f"console-{self._stream}", daemon=True
        )
        self._reader.start()

    def _read(self) -> None:
        ws = self._ws
        try:
            for raw in ws:
                msg = json.loads(raw)
                if msg.get("t") == "about":
                    self._about = str(msg.get("d") or "")
                elif msg.get("t") == "note":
                    self._note(str(msg.get("d") or ""), bool(msg.get("standing")))
                self._heard.set()
                if msg.get("t") == "data":
                    at = msg.get("at")
                    if at is not None and msg["d"].strip():
                        self._spoke_at = at if self._spoke_at is None else max(self._spoke_at, at)
                    self._playout.push("data", msg["d"], at)
                elif msg.get("t") == "sent":
                    if msg.get("at") is not None:
                        self._acks.append(msg["at"])
                    # the agent wrote it then: on the playout's timeline, like the output it answers
                    sent = self._playout.local_time(msg.get("at"))
                    if sent is not None:
                        self.sent_at = sent
                elif msg.get("t") == "gone":
                    try:
                        raise_error(msg["error"])
                    except DriverError as e:
                        self._playout.push("gone", e)  # after the output before it
        except Exception as e:
            if not self._closed:
                self._set_gone(
                    AgentUnreachable(
                        f"console stream from agent {self._lease.client.ref.name} dropped: {e}"
                    )
                )
            return
        if not self._closed:
            self._set_gone(
                AgentUnreachable(f"agent {self._lease.client.ref.name} closed the console stream")
            )

    def describe(self) -> str:
        self._heard.wait(ABOUT_S)
        return self._about or self._driver

    def expect(self, pattern: str | re.Pattern[str], timeout: str | float = 10) -> re.Match[str]:
        start = time.monotonic()
        first, self._expect_from = self._expect_from, self._writes
        try:
            return super().expect(pattern, timeout)
        except ExpectTimeout as e:
            # Quiet because the board is, or because the network held its output up?
            trouble = self._lease.link_trouble(start)
            if trouble is None:
                if not e.silent and e.received_any and self._silent_since(first):
                    raise ExpectTimeout(
                        e.pattern, e.timeout, e.received_any, e.tail, silent=True
                    ) from None
                raise
            raise AgentUnreachable(
                f"no {e.pattern!r} on the console of {self._stream} within {e.timeout:g}s while "
                f"{trouble}"
            ) from e

    def _silent_since(self, first: int) -> bool:
        """Nothing left the board after command ``first`` went out (both on the agent's clock).
        False when there was no command, or the agent hasn't said when it sent it."""
        if first >= self._writes or first >= len(self._acks):
            return False
        return self._spoke_at is None or self._spoke_at <= self._acks[first]

    def mark(self) -> None:
        self._playout.flush()
        super().mark()

    def _deliver(self, kind: str, payload: Any) -> None:
        if kind == "data":
            # stamped with its slot on the timeline, not the moment the playout got to it
            self._feed(payload.encode("utf-8"), at=self._playout.delivering)
        else:
            self._set_gone(payload)

    def _write(self, data: bytes) -> None:
        if self._lease.lost is not None:
            raise self._lease.lost
        try:
            self._ws.send(data)
            self._writes += 1
        except Exception as e:
            raise AgentUnreachable(
                f"sending to the console on agent {self._lease.client.ref.name}: {e}"
            ) from None

    def _close(self) -> None:
        self._playout.close()
        if self._ws is not None:
            with contextlib.suppress(Exception):
                self._stack.close()


class RemoteSlot:
    """A slot's driver, or an instrument, on the agent (decision 0021): any method the agent
    runs for it (``slots.REMOTE``, or a plain instrument's) is forwarded to its generic call.
    ``gpio.set`` and ``wait_edge`` return times on the agent's clock, so their differences
    measure the board, not the network (D20). Meter samples come back whole. Its times are
    :class:`~hillab.util.hosttime.HostTime`, which refuse to mix with another host's."""

    def __init__(
        self,
        node: RemoteNode,
        slot: str,
        driver: str,
        *,
        instrument: str | None = None,
    ):
        self._node = node
        self.slot = slot
        self.name = driver
        self._instrument = instrument

    def __getattr__(self, op: str) -> Any:
        if op.startswith("_"):
            raise AttributeError(op)
        from hillab.station.drivers.slots import REMOTE

        if self._instrument is None and op not in REMOTE.get(self.slot, ()):
            raise AttributeError(f"{self.slot} has no remote operation {op!r}")
        return lambda *args, **kwargs: self._call(op, list(args), kwargs)

    def _call(self, op: str, args: list[Any], kwargs: dict[str, Any]) -> Any:
        from hillab.station.drivers.slots import wait_of

        node = self._node
        lease = node._lease
        # a time the test hands back (``wait_edge(after=...)``) must be from the agent's clock
        args = [on_clock(a, lease.clock, lease.host) for a in args]
        kwargs = {k: on_clock(v, lease.clock, lease.host) for k, v in kwargs.items()}
        timeout = OP_S + wait_of(self.slot, op, args, kwargs)
        if self._instrument is not None:
            path, body = f"instruments/{self._instrument}/call", {}
            label = f"agent:{self._instrument}"
        else:
            path, body = f"nodes/{node.role}/call", {"slot": self.slot}
            label = f"agent:{self.name}"
        body |= {"op": op, "args": args, "kwargs": kwargs}
        detail = " ".join(str(a) for a in [*args, *kwargs.values()])[:80]
        with node.actions.track(label, op, detail):
            result = lease.call(path, body, timeout)
        if self.slot == "meter" and op == "sample":
            from hillab.station.drivers.meter import Series

            series = Series.from_wire(result)
            series.started_at = lease.time(series.started_at)
            return series
        if self.slot == "gpio" and op in ("set", "wait_edge") and isinstance(result, int | float):
            return lease.time(result)
        return result

    def close(self) -> None:
        pass  # the agent releases its drivers when the lease ends


class RemoteShell:
    """``station.shell.NodeShell``'s interface, each call made by the agent."""

    def __init__(self, node: RemoteNode):
        self._node = node
        self.via: str | None = None

    def _call(self, body: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        n = self._node
        with n.actions.track(
            "agent:shell", str(body["action"]), str(body.get("command") or body.get("remote") or "")
        ):
            r = n._lease.call(
                f"nodes/{n.role}/shell", {**body, "timeout": timeout_s}, timeout=timeout_s + 30
            )
        self.via = r.get("via", self.via)
        return r

    def run(self, command: str, timeout: str | float = "60s") -> Any:
        from hillab.station.linux import Result
        from hillab.station.shell import _seconds

        r = self._call({"action": "run", "command": command}, _seconds(timeout))
        return Result(int(r["rc"]), str(r["output"]))

    def run_ok(self, command: str, timeout: str | float = "60s") -> str:
        r = self.run(command, timeout)
        if r.rc != 0:
            raise DriverError(
                f"{command!r} exited {r.rc}: {r.output.strip()[-500:]}", code="command_failed"
            )
        return r.output

    def put(self, local: Path | str, remote: str, timeout: str | float = "300s") -> None:
        from hillab.station.shell import _seconds

        files = self._node._upload(FlashImage(None, {"file": Path(local)}))
        self._call({"action": "put", "remote": remote, "files": files}, _seconds(timeout))

    def get(self, remote: str, timeout: str | float = "300s") -> bytes:
        import base64

        from hillab.station.shell import _seconds

        r = self._call({"action": "get", "remote": remote}, _seconds(timeout))
        return base64.b64decode(r["data"])


class RemoteNode:
    """A node on an agent: the interface of :class:`~hillab.station.handle.Node`."""

    image: FlashImage | None = None

    def __init__(
        self,
        lease: _Lease,
        role: str,
        device: Device,
        labels: dict[str, str],
        actions: ActionLog,
        log_path: Path | None,
    ):
        self._lease = lease
        self.role = role
        self.target = device.target
        self.labels = labels
        self.actions = actions
        self.allow_protection_writes = device.allow_protection_writes
        from hillab.station.linux import BOOTLOADER_FLASH

        self.flash_driver = device.flash.driver if device.flash is not None else None
        self._flash_wait = flash_wait(device)
        self.bootloader = self.flash_driver in BOOTLOADER_FLASH
        self.boot = device.boot
        driver = device.power.driver if device.power else "none"
        self.power: Any = RemoteSlot(self, "power", driver)
        self._console: Any = None
        self._others: dict[str, Any] = {}
        self._console_name = "console"
        for i, (name, cfg) in enumerate(device.named_consoles().items()):
            if cfg.driver == "none":
                continue
            stream = name if i else None  # the default's address is every release's
            con = RemoteConsole(
                lease, role, console_log(log_path, stream), actions, cfg.driver, stream
            )
            if i:
                self._others[name] = con
            else:
                self._console, self._console_name = con, name
        self._dut_id: str | None = None
        self._gpio = (
            RemoteSlot(self, "gpio", device.gpio.driver)
            if device.gpio and device.gpio.driver != "none"
            else None
        )
        self._meter: RemoteSlot | None = None  # set by open_remote_station
        self.instruments: dict[str, Any] = {}  # by id, as Node's

    @property
    def meter(self) -> Any:
        if self._meter is None:
            raise DriverError(f"node {self.role!r} has no meter", code="no_meter")
        return self._meter

    @property
    def gpio(self) -> Any:
        if self._gpio is None:
            raise DriverError(f"node {self.role!r} has no gpio", code="no_gpio")
        return self._gpio

    @property
    def console(self) -> Console:
        if self._console is None:
            raise DriverError(f"node {self.role!r} has no console", code="no_console")
        if not self._console.is_open:
            self._console.open()
        return self._console

    @property
    def has_console(self) -> bool:
        return self._console is not None

    @property
    def consoles(self) -> Consoles:
        """Every console by name (``Node.consoles``)."""
        return Consoles(self)

    def flash(self, image: FlashImage) -> None:
        from hillab.station.guard import guard

        # The agent checks too (it owns the board); checking here saves the upload.
        guard(image, allow=self.allow_protection_writes, where=f"node {self.role!r}")
        from hillab.station.drivers import flash_files

        # only what the board's flash driver reads (a Linux artifact's kernels and FITs: no)
        files = self._upload(
            FlashImage(image.artifact, flash_files(self.flash_driver, dict(image.files)))
        )
        for con in self.consoles.opened():
            con.mark()
        with self.actions.track("agent:flash", "flash", image.artifact or ""):
            self._flash_call("flash", {"artifact": image.artifact, "files": files})

    def _upload(self, image: FlashImage) -> dict[str, str]:
        from hillab.remote.artifacts import upload

        files = {}
        with self.actions.track("agent", "upload", image.artifact or ""):
            for rel, path in image.files.items():
                # streamed from disk, resumed after a dropped link (decision 0022)
                files[rel] = upload(self._lease.client, Path(path), self._lease.token)
        return files

    def oeqa(self, export: Path, suites: list[str], timeout: float) -> dict[str, Any]:
        """The agent runs Yocto's exported tests against the board: its link to it is there."""
        files = self._upload(FlashImage(None, {"testexport.tar.gz": export}))
        with self.actions.track("agent:oetest", "run", " ".join(suites)):
            return self._lease.call(
                f"nodes/{self.role}/oeqa",
                {"files": files, "suites": suites, "timeout": timeout},
                timeout=timeout + 120,
            )

    def boot_to_shell(self) -> float:
        """Power on a Linux node and boot it to a root shell on its console: through U-Boot on
        a board, straight to the kernel in QEMU (``station/linux.py``). Write its image first
        (``flash``). Returns the seconds to the shell; raises ``BootFailed`` naming the step."""
        from hillab.station.linux import BootSequence

        return BootSequence.of(self).to_shell().total_s

    @property
    def shell(self) -> RemoteShell:
        """``dut.shell`` on the agent, which has the link to the board (decision 0025)."""
        if getattr(self, "_shell", None) is None:
            self._shell = RemoteShell(self)
        return self._shell

    def _flash_call(self, op: str, kwargs: dict[str, Any] | None = None) -> Any:
        return self._lease.call(
            f"nodes/{self.role}/call",
            {"slot": "flash", "op": op, "kwargs": kwargs or {}},
            self._flash_wait,
        )

    def identify(self, seconds: float) -> dict[str, Any]:
        """What each of the board's ports prints after a reset (``station/identify.py``)."""
        with self.actions.track("agent:console", "identify"):
            try:
                return self._lease.call(
                    f"nodes/{self.role}/identify", {"seconds": seconds}, self._flash_wait + seconds
                )
            except DriverError as e:
                if "no operation" not in str(e):
                    raise
                raise DriverError(
                    "the station's agent runs a HIL Lab release without `identify`: update it there",
                    code="not_supported",
                ) from e

    def erase(self) -> None:
        with self.actions.track("agent:flash", "erase"):
            self._flash_call("erase")

    def reset(self) -> None:
        for con in self.consoles.opened():
            con.mark()
        with self.actions.track("agent:flash", "reset"):
            self._flash_call("reset")

    @property
    def dut_id(self) -> str | None:
        if self._dut_id is None:
            try:
                self._dut_id = self._flash_call("device_id")
            except DriverError:
                return None
        return self._dut_id

    def close(self) -> None:
        for con in self.consoles.drivers().values():
            con.close()

    def self_check(self) -> list[tuple[str, bool, str]]:
        return [tuple(c) for c in self._lease.call(f"nodes/{self.role}/self_check")]  # type: ignore[misc]


class RemoteStationHandle(StationHandle):
    lease: _Lease | None = None

    def close(self) -> None:
        super().close()
        if self.lease is not None:
            res = self.lease.end()
            self.lease = None
            if res and res.get("actions") and self.attachments is not None:
                with contextlib.suppress(OSError):
                    (self.attachments / "agent-actions.log").write_text(
                        res["actions"], encoding="utf-8"
                    )


def open_remote_station(
    station: Station,
    attachments: Path | None = None,
    actions: ActionLog | None = None,
    roles: dict[str, Device] | None = None,
    open_consoles: bool = True,
    holder: str = "coordinator",
    log_names: dict[str, str] | None = None,
) -> StationHandle:
    assert station.agent is not None
    actions = actions or ActionLog(path=attachments / "driver-actions.log" if attachments else None)
    client = AgentClient(station.agent)
    with actions.track(f"agent:{station.agent.name}", "lease", station.qualified_id):
        lease = _Lease(client, station, holder)
    nodes: dict[str, Any] = {}
    for role, device in (roles or {d.role: d for d in station.devices}).items():
        log_role = (log_names or {}).get(role, role)
        log = attachments / f"console-{log_role}.log" if attachments else None
        nodes[role] = RemoteNode(lease, role, device, station.device_labels(device), actions, log)
    for inst in station.instruments:
        if instrument_role(station, inst) not in nodes:
            continue
        node = nodes[instrument_role(station, inst)]
        proxy = RemoteSlot(node, inst.kind, inst.driver, instrument=inst.id)
        node.instruments[inst.id] = proxy
        if inst.kind == "meter" and node._meter is None:
            node._meter = proxy
    handle = RemoteStationHandle(
        id=station.qualified_id,
        nodes=nodes,
        actions=actions,
        station=station,
        attachments=attachments,
    )
    handle.lease = lease
    if open_consoles:
        try:
            for n in nodes.values():
                for name in n.consoles:
                    n.consoles[name].open()
        except Exception:
            handle.close()
            raise
    return handle


def remote_teardown(station: Station, attachments: Path | None = None) -> Any:
    """Station teardown through the agent: ends any lease the coordinator left, then tears down."""
    from hillab.sched.executor import Teardown

    assert station.agent is not None
    try:
        r = AgentClient(station.agent).request(
            "POST",
            f"/stations/{station.qualified_id.replace('/', '~')}/teardown",
            {},
            timeout=teardown_wait(station),
        )
    except DriverError as e:
        # Unreachable: the agent tears down on its own when the lease's heartbeats stop (D19).
        return Teardown(False, str(e), e.code, e.equipment)
    if attachments is not None and r.get("actions"):
        attachments.mkdir(parents=True, exist_ok=True)
        (attachments / "station-teardown.log").write_text(r["actions"], encoding="utf-8")
    return Teardown(
        bool(r.get("ok")),
        r.get("message", ""),
        r.get("code"),
        _agents_equipment(station, r.get("equipment")),
    )


def _agents_equipment(station: Station, equipment: Any) -> str | None:
    """An equipment id an agent's answer names, lab-wide (``pi/hub:1-1.2``)."""
    if not isinstance(equipment, str) or not equipment:
        return None
    if "/" in equipment or station.agent is None or "/" in station.agent.name:
        return equipment
    return f"{station.agent.name}/{equipment}"


def remote_canary(
    station: Station, workdir: Path
) -> tuple[bool, str, float, str | None, str | None]:
    """Run the station's canary on its agent (the image lives there)."""
    assert station.agent is not None
    try:
        r = AgentClient(station.agent).request(
            "POST",
            f"/stations/{station.qualified_id.replace('/', '~')}/canary",
            {},
            timeout=canary_wait(station),
        )
    except DriverError as e:
        # 409: the station is held on the agent (a lease still ending): no verdict on the board
        busy = getattr(e, "http_status", None) == 409
        return False, str(e), 0.0, "station_busy" if busy else e.code, e.equipment
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "driver-actions.log").write_text(r.get("actions") or "", encoding="utf-8")
    return (
        bool(r["ok"]),
        r["message"],
        float(r["duration_s"]),
        r.get("code"),
        _agents_equipment(station, r.get("equipment")),
    )
