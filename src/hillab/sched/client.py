"""Talk to a running daemon over its Unix socket (decision D4)."""

from __future__ import annotations

import http.client
import json
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from hillab.home import Home


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float = 60):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        if not hasattr(socket, "AF_UNIX"):  # Windows' Python: there's no local daemon (D71)
            raise FileNotFoundError(self._path)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


class DaemonError(Exception):
    pass


def _loopback(host: str | None) -> bool:
    import ipaddress

    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def session_transport_error(url: str) -> str | None:
    """Why a login session may not travel to ``url`` (None: it may): https, or this machine."""
    parts = urlsplit(url)
    if parts.scheme == "https" or _loopback(parts.hostname):
        return None
    return (
        f"refusing to send your login session over plain {parts.scheme or 'http'} to "
        f"{parts.hostname}: use the coordinator's https:// URL"
    )


def check_transport(url: str, credential: str | None) -> str | None:
    """Is it safe to send ``credential`` to ``url``? A person's session (``hlsess_``) goes over
    https only, or to this machine: raises DaemonError. A token over plain http to another
    machine: returns the warning to print (stderr)."""
    from hillab.principal import SESSION_PREFIX

    parts = urlsplit(url)
    if not credential or parts.scheme == "https" or _loopback(parts.hostname):
        return None
    if credential.startswith(SESSION_PREFIX):
        raise DaemonError(session_transport_error(url))
    return (
        f"warning: sending a token over plain {parts.scheme or 'http'} to {parts.hostname}: "
        "anyone on the path can read it; use the coordinator's https:// URL"
    )


def credential_for(url: str) -> str | None:
    """What a CLI command sends to a coordinator at ``url``: ``HILLAB_TOKEN`` (machines and
    CI), else this machine's session from ``hillab login`` (decision 0016)."""
    import os

    from hillab import plugins

    return os.environ.get("HILLAB_TOKEN") or plugins.stored_credential(url)


def _no_redirect(resp: http.client.HTTPResponse) -> None:
    """A redirect isn't followed (the credential would go wherever it points): an error."""
    if 300 <= resp.status < 400:
        raise DaemonError(
            f"the coordinator redirected (HTTP {resp.status}) to "
            f"{resp.getheader('Location') or '?'}: use that URL if you trust it"
        )


class DaemonClient:
    """The daemon's API: over its Unix socket (``home``), or over TCP (``url`` and a token)."""

    def __init__(self, home: Home | None, url: str | None = None, token: str | None = None):
        if home is None and url is None:
            raise ValueError("give a home (Unix socket) or a url")
        self.home = home
        self.url = urlsplit(url) if url else None
        self.token = token
        self._checked = False

    def _connection(self, timeout: float) -> http.client.HTTPConnection:
        if self.url is None:
            assert self.home is not None
            return _UnixConnection(str(self.home.socket), timeout=timeout)
        if not self._checked:  # once: a session never leaves over http (DaemonError)
            warning = check_transport(self.url.geturl(), self.token)
            self._checked = True
            if warning:
                import sys

                print(warning, file=sys.stderr)
        # http.client follows no redirect: the Authorization header goes to this host only
        cls = (
            http.client.HTTPSConnection
            if self.url.scheme == "https"
            else http.client.HTTPConnection
        )
        return cls(self.url.netloc, timeout=timeout)

    def alive(self) -> bool:
        if self.url is None:
            assert self.home is not None
            if not self.home.socket.exists():
                return False
        try:
            self.get("/status", timeout=3)
            return True
        except (OSError, DaemonError):
            return False

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 60
    ) -> Any:
        conn = self._connection(timeout)
        try:
            data = json.dumps(body).encode() if body is not None else None
            headers = {"Content-Type": "application/json"} if data else {}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            if self.url is not None:
                path = self.url.path.rstrip("/") + path
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            _no_redirect(resp)
            payload = json.loads(resp.read() or b"{}")
            if resp.status >= 400:
                raise DaemonError(payload.get("error") or f"HTTP {resp.status}")
            return payload
        finally:
            conn.close()

    def get_bytes(self, path: str, timeout: float = 60) -> bytes:
        """A raw GET (an attachment); errors as for JSON calls."""
        conn = self._connection(timeout)
        try:
            headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
            if self.url is not None:
                path = self.url.path.rstrip("/") + path
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            _no_redirect(resp)
            data = resp.read()
            if resp.status >= 400:
                try:
                    msg = json.loads(data).get("error")
                except ValueError:
                    msg = None
                raise DaemonError(msg or f"HTTP {resp.status}")
            return data
        finally:
            conn.close()

    def download(self, path: str, dest: Path, sha256: str, timeout: float = 60) -> None:
        """A raw GET into the file ``dest``, checked against its digest."""
        import hashlib

        conn = self._connection(timeout)
        try:
            headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
            if self.url is not None:
                path = self.url.path.rstrip("/") + path
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            _no_redirect(resp)
            if resp.status >= 400:
                try:
                    msg = json.loads(resp.read()).get("error")
                except ValueError:
                    msg = None
                raise DaemonError(msg or f"HTTP {resp.status}")
            h = hashlib.sha256()
            with dest.open("wb") as f:
                while chunk := resp.read(1 << 20):
                    h.update(chunk)
                    f.write(chunk)
        finally:
            conn.close()
        if h.hexdigest() != sha256.removeprefix("sha256:"):
            dest.unlink(missing_ok=True)
            raise DaemonError(f"{dest.name} arrived incomplete or changed: try again")

    def get(self, path: str, timeout: float = 60) -> Any:
        return self._request("GET", path, timeout=timeout)

    def stream(self, path: str, timeout: float = 60) -> Iterator[tuple[str, Any]]:
        """A server-sent event stream (``GET /events``): ``(event, data)`` as each arrives.
        ``timeout``: the longest quiet spell (the server sends a keep-alive every 15 s)."""
        conn = self._connection(timeout)
        try:
            headers = {"Accept": "text/event-stream"}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            if self.url is not None:
                path = self.url.path.rstrip("/") + path
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            _no_redirect(resp)
            if resp.status >= 400:
                try:
                    msg = json.loads(resp.read()).get("error")
                except ValueError:
                    msg = None
                raise DaemonError(msg or f"HTTP {resp.status}")
            kind, data = "message", []
            for raw in resp:
                line = raw.decode("utf-8").rstrip("\r\n")
                if not line:  # an event ends at a blank line
                    if data:
                        yield kind, json.loads("\n".join(data))
                    kind, data = "message", []
                elif line.startswith("event:"):
                    kind = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
        finally:
            conn.close()

    def post(self, path: str, body: dict[str, Any], timeout: float = 60) -> Any:
        return self._request("POST", path, body, timeout=timeout)

    def submit(self, body: dict[str, Any]) -> str:
        return self.post("/runs", body)["run_id"]

    def follow(
        self, run_id: str, listener: Callable[[str, dict[str, Any]], None] | None
    ) -> dict[str, Any]:
        after = 0
        while True:
            res = self.get(f"/runs/{run_id}/events?after={after}&wait=10", timeout=45)
            for ev in res["events"]:
                if listener is not None:
                    listener(ev["kind"], ev["data"])
            after = res["next"]
            if res["done"]:
                break
        return self.get(f"/runs/{run_id}")

    def submit_and_follow(
        self,
        req: Any,
        listener: Callable[[str, dict[str, Any]], None] | None,
        inventory: Path | None = None,
    ) -> dict[str, Any]:
        from hillab.sched.runstate import request_to_json

        body = request_to_json(req, inventory=str(inventory.resolve()) if inventory else None)
        body["trigger"] = "manual"
        run_id = self.submit(body)
        return self.follow(run_id, listener)
