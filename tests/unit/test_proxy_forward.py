"""The station proxy's call to an agent (service/workers/proxy.forward)."""

from __future__ import annotations

import socket
import struct
import threading
from types import SimpleNamespace

from jigworks.service.workers.proxy import forward


def test_an_agents_refusal_stands_when_it_closes_before_its_body_is_read():
    """An agent that sends 403 and resets the connection: the caller still gets 403, never an
    error of the proxy's own (a 500 that hid the refusal, seen in test_fork_pr_kit)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def agent() -> None:
        conn, _ = srv.accept()
        conn.recv(65536)
        conn.sendall(
            b"HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\n"
            b'Content-Length: 1000\r\n\r\n{"error"'
        )
        # a reset, not a clean close: SO_LINGER with a zero timeout
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        conn.close()

    t = threading.Thread(target=agent, daemon=True)
    t.start()
    port = srv.getsockname()[1]
    a = SimpleNamespace(url=f"http://127.0.0.1:{port}", name="a1", label=None)
    status, body, ctype = forward(a, "POST", "/stations/x/power", b"{}", "tok", 5)
    t.join(5)
    srv.close()
    assert status == 403
    assert body == b"" and ctype == ""
