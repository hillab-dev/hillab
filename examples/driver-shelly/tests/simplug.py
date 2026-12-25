"""A simulated Shelly Gen2+ plug: the part of its RPC API the drivers use, over real HTTP,
with SHA-256 digest auth when it has a password."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class SimPlug:
    def __init__(
        self,
        password: str | None = None,
        current_on: float = 0.042,
        relay_delay: float = 0.0,
        port: int = 0,
    ):
        self.password = password
        self.current_on = current_on
        self.output = True
        self.started = time.monotonic() - 3600  # a power cycle sets it to now
        self.relay_delay = relay_delay  # seconds GetStatus reports the old output after a Set
        self.stale = True
        self.stale_until = 0.0
        self.calls: list[str] = []
        self.changes: list[tuple[float, bool]] = []  # (monotonic time, output)
        self.realm = "shellyplugusg4-a0b1c2d3e4f5"
        self._nonces: set[str] = set()
        plug = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:
                plug._handle(self)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def host(self) -> str:
        return f"127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> SimPlug:
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _authorized(self, req: BaseHTTPRequestHandler) -> bool:
        if self.password is None:
            return True
        auth = req.headers.get("Authorization", "")
        f = dict(re.findall(r'(\w+)="?([^",]*)"?', auth))
        if f.get("nonce") not in self._nonces or f.get("uri") != req.path:
            return False

        def h(text: str) -> str:
            return hashlib.sha256(text.encode()).hexdigest()

        ha1 = h(f"admin:{self.realm}:{self.password}")
        ha2 = h(f"GET:{req.path}")
        want = h(f"{ha1}:{f['nonce']}:{f.get('nc')}:{f.get('cnonce')}:auth:{ha2}")
        return f.get("response") == want

    def _handle(self, req: BaseHTTPRequestHandler) -> None:
        url = urllib.parse.urlsplit(req.path)
        if not self._authorized(req):
            nonce = secrets.token_hex(8)
            self._nonces.add(nonce)
            self._reply(
                req,
                401,
                {"code": 401, "message": "Unauthorized"},
                {
                    "WWW-Authenticate": f'Digest qop="auth", realm="{self.realm}", '
                    f'nonce="{nonce}", algorithm=SHA-256'
                },
            )
            return
        method = url.path.removeprefix("/rpc/")
        params = {k: json.loads(v) for k, v in urllib.parse.parse_qsl(url.query)}
        self.calls.append(method)
        if method == "Shelly.GetDeviceInfo":
            self._reply(req, 200, {"model": "S4PL-00116US", "gen": 4, "ver": "1.5.1"})
        elif method == "Sys.GetStatus":
            self._reply(req, 200, {"uptime": int(time.monotonic() - self.started)})
        elif method == "Switch.Set" and params.get("id") == 0:
            was, self.output = self.output, bool(params["on"])
            self.changes.append((time.monotonic(), self.output))
            # a real plug can report its old output for a moment after Switch.Set
            self.stale_until = time.monotonic() + self.relay_delay
            self.stale = was
            self._reply(req, 200, {"was_on": was})
        elif method == "Switch.GetStatus" and params.get("id") == 0:
            on = self.stale if time.monotonic() < self.stale_until else self.output
            self._reply(
                req,
                200,
                {
                    "id": 0,
                    "output": on,
                    "apower": round(120.2 * self.current_on, 1) if on else 0.0,
                    "voltage": 120.2,
                    "current": self.current_on if on else 0.0,
                    "aenergy": {"total": 12.5},
                },
            )
        else:
            self._reply(req, 404, {"code": 404, "message": f"No handler for {method}"})

    @staticmethod
    def _reply(
        req: BaseHTTPRequestHandler, code: int, body: Any, headers: dict[str, str] | None = None
    ) -> None:
        data = json.dumps(body).encode()
        req.send_response(code)
        req.send_header("Content-Type", "application/json")
        req.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            req.send_header(k, v)
        req.end_headers()
        req.wfile.write(data)
