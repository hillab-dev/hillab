"""Loopback listeners for tests that start a server: a free port, HTTP servers that bind fast."""

from __future__ import annotations

import socket
import socketserver
from http.server import HTTPServer


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LoopbackHTTPServer(HTTPServer):
    """``HTTPServer.server_bind`` looks the host's name up (``socket.getfqdn``), which can stall
    for tens of seconds on a CI runner; a loopback server needs no name."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


class ThreadingLoopbackHTTPServer(socketserver.ThreadingMixIn, LoopbackHTTPServer):
    daemon_threads = True
