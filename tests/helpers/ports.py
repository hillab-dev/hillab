"""Loopback listeners for tests that start a server: a free port, HTTP servers that bind fast."""

from __future__ import annotations

import random
import socket
import socketserver
from collections import deque
from http.server import HTTPServer

# Below where systems take ports for outgoing connections and for bind(0) (from 32768 on Linux,
# 49152 on macOS and Windows): a port from there can be gone before the test's server has it
FIRST, LAST = 20000, 32000
_next = random.SystemRandom().randrange(FIRST, LAST)
# UDP sockets on the ports given out last. A TCP server can still have the port, and no other
# test process is given it: they're closed as new ones come, or when the process ends
_held: deque[socket.socket] = deque()
HOLD = 32


def free_port() -> int:
    """A TCP port on 127.0.0.1 for a server the test is about to start."""
    global _next
    for _ in range(LAST - FIRST):
        port = _next
        _next = FIRST + (port + 1 - FIRST) % (LAST - FIRST)
        hold = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            hold.bind(("127.0.0.1", port))
            with socket.socket() as s:
                s.bind(("127.0.0.1", port))
        except OSError:  # another test's, or some program's
            hold.close()
            continue
        _held.append(hold)
        if len(_held) > HOLD:
            _held.popleft().close()
        return port
    raise RuntimeError(f"no free port from {FIRST} to {LAST}")


class LoopbackHTTPServer(HTTPServer):
    """``HTTPServer.server_bind`` looks the host's name up (``socket.getfqdn``), which can stall
    for tens of seconds on a CI runner; a loopback server needs no name."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


class ThreadingLoopbackHTTPServer(socketserver.ThreadingMixIn, LoopbackHTTPServer):
    daemon_threads = True
