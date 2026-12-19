"""The sandbox's way to the internet (decision 0015, section 6: the ``egress`` network policy).

A sandbox that prepares an environment for an untrusted run (west, pip, SDK and ESP-IDF
downloads) still runs with no network. Its only way out is a Unix socket to this proxy, which
the worker runs for that one job:

* It takes ``CONNECT host:port`` only (HTTPS, git over HTTPS, pip): no plain HTTP, no other
  protocol. ``ports`` limits the port (443 by default).
* It resolves the host itself and connects to an address it checked: a public one
  (``ipaddress.is_global``), never loopback, the LAN, link-local, CGNAT (Tailscale's
  100.64/10) or one of ``deny`` (the coordinator's addresses, wherever it is). A name that
  resolves to one of those is refused, and the connection goes to the address checked, so a
  second lookup can't change it.
* Every request is logged, allowed or refused, to the job's ``egress.log``.

Inside the sandbox a small forwarder (``INSIDE_SOURCE``, written next to the socket and run by
the image's own ``python3``)
listens on ``127.0.0.1:PORT`` and forwards each connection to the socket; the job's
``HTTPS_PROXY`` points there.
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
import socket
import socketserver
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

INSIDE_PORT = 3128
INSIDE_DIR = "/run/hillab-egress"


def _pipe(a: socket.socket, b: socket.socket) -> None:
    """Copy both ways until either side closes."""

    def one(src: socket.socket, dst: socket.socket) -> None:
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s, how in ((dst, socket.SHUT_WR), (src, socket.SHUT_RD)):
                with contextlib.suppress(OSError):
                    s.shutdown(how)

    t = threading.Thread(target=one, args=(b, a), daemon=True)
    t.start()
    one(a, b)
    t.join()


def public(addr: str) -> bool:
    ip = ipaddress.ip_address(addr)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global


class EgressProxy:
    """The worker's side: a CONNECT proxy on ``socket_path`` for one job."""

    def __init__(
        self,
        socket_path: Path,
        log: Path,
        *,
        ports: Iterable[int] = (443,),
        deny: Iterable[str] = (),
        allowed: Callable[[str], bool] = public,
    ):
        self.path = socket_path
        self.log_path = log
        self.ports = set(ports)
        self.deny = set(deny)
        self.allowed = allowed  # an address's check (tests replace it)
        self._lock = threading.Lock()
        self._server: socketserver.ThreadingUnixStreamServer | None = None

    def log(self, line: str) -> None:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self._lock, self.log_path.open("a", encoding="utf-8") as f:
            f.write(f"{stamp} {line}\n")

    def check(self, host: str, port: int) -> tuple[str | None, str]:
        """The address to connect to, or None and why not."""
        if port not in self.ports:
            return None, f"port {port} isn't allowed ({', '.join(map(str, sorted(self.ports)))})"
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as e:
            return None, f"can't resolve: {e}"
        addrs = list(dict.fromkeys(str(i[4][0]) for i in infos))
        bad = [a for a in addrs if a in self.deny or not self.allowed(a)]
        if bad:
            # one bad address is enough: a name that points at the LAN isn't the internet
            return None, f"resolves to {', '.join(bad)}: not a public address"
        if not addrs:
            return None, "no address"
        return addrs[0], ""

    def handle(self, conn: socket.socket) -> None:
        f = conn.makefile("rb")
        try:
            line = f.readline(4096).decode("latin-1").strip()
            while True:  # the headers: none matter
                h = f.readline(8192)
                if not h or h in (b"\r\n", b"\n"):
                    break
        except OSError:
            return
        if not line:
            return  # a connection that sent nothing (the sandbox's check that it's listening)
        method, _, rest = line.partition(" ")
        target = rest.partition(" ")[0]
        if method.upper() != "CONNECT":
            self.log(f"refused {method} {target}: only CONNECT (HTTPS) goes out")
            conn.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
            return
        host, _, port_s = target.rpartition(":")
        host = host.strip("[]")
        try:
            port = int(port_s)
        except ValueError:
            conn.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            return
        addr, why = self.check(host, port)
        if addr is None:
            self.log(f"refused {host}:{port}: {why}")
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        try:
            up = socket.create_connection((addr, port), timeout=30)
        except OSError as e:
            self.log(f"failed {host}:{port} ({addr}): {e}")
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return
        self.log(f"allowed {host}:{port} ({addr})")
        up.settimeout(None)
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        with up:
            _pipe(conn, up)

    def start(self) -> None:
        proxy = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                proxy.handle(self.request)

        self.path.unlink(missing_ok=True)
        (self.path.parent / FORWARDER).write_text(INSIDE_SOURCE, encoding="utf-8")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        server = socketserver.ThreadingUnixStreamServer(str(self.path), Handler)
        server.daemon_threads = True
        os.chmod(self.path, 0o666)  # the sandbox's user may be another uid (user namespace)
        self._server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        self.path.unlink(missing_ok=True)

    def __enter__(self) -> EgressProxy:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


# The sandbox's side, as a program of its own: it runs in any image with python3 (the kas
# image has no HIL Lab). The proxy writes it next to its socket (FORWARDER).
INSIDE_SOURCE = r"""
import socket, socketserver, sys, threading

def pipe(a, b):
    def one(src, dst):
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s, how in ((dst, socket.SHUT_WR), (src, socket.SHUT_RD)):
                try:
                    s.shutdown(how)
                except OSError:
                    pass
    t = threading.Thread(target=one, args=(b, a), daemon=True)
    t.start()
    one(a, b)
    t.join()

def main(path, port):
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                up.connect(path)
            except OSError:
                return
            with up:
                pipe(self.request, up)

    socketserver.ThreadingTCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler) as server:
        server.daemon_threads = True
        server.serve_forever()

if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
"""
FORWARDER = "forwarder.py"


def inside(socket_path: str, port: int = INSIDE_PORT) -> None:
    """The sandbox's side: 127.0.0.1:``port`` to the proxy's socket, per connection."""
    ns: dict = {"__name__": "hl_egress_inside"}
    exec(INSIDE_SOURCE, ns)
    ns["main"](socket_path, port)


def proxy_env(port: int = INSIDE_PORT) -> dict[str, str]:
    url = f"http://127.0.0.1:{port}"
    return {
        "HTTPS_PROXY": url,
        "https_proxy": url,
        "HTTP_PROXY": url,
        "http_proxy": url,
        "NO_PROXY": "",
        "no_proxy": "",
    }


if __name__ == "__main__":  # python3 -m hillab.service.workers.egress inside SOCKET [PORT]
    if len(sys.argv) >= 3 and sys.argv[1] == "inside":
        inside(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else INSIDE_PORT)
    else:
        sys.exit("usage: python3 -m hillab.service.workers.egress inside SOCKET [PORT]")
