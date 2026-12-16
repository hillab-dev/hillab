"""The agent client's transport failures (found on the bench, M5): a response cut off mid-body is
the link's fault (agent_unreachable, retried elsewhere), never an engine error."""

from __future__ import annotations

import re
import socket
import threading

import pytest

from jigworks.remote.client import AgentClient
from jigworks.remote.protocol import AgentUnreachable
from jigworks.station.inventory import AgentRef
from jigworks.testkit.diagnosers import diagnose_exception


def _cut_off_server() -> tuple[socket.socket, int]:
    """Answers one request with headers promising 11 bytes, then hangs up: what an agent
    restarting mid-response looks like (http.client.IncompleteRead)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve() -> None:
        conn, _ = srv.accept()
        # the whole request first: closing with bytes unread sends a reset, and the client
        # sees ECONNRESET instead of a body cut short
        got = b""
        while b"\r\n\r\n" not in got:
            got += conn.recv(65536)
        head, _, body = got.partition(b"\r\n\r\n")
        m = re.search(rb"(?i)content-length: *(\d+)", head)
        while m and len(body) < int(m.group(1)):
            body += conn.recv(65536)
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\n\r\n"
        )
        conn.shutdown(socket.SHUT_WR)  # a clean end of stream, 11 bytes short
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv, srv.getsockname()[1]


def test_a_response_cut_off_mid_body_is_an_unreachable_agent():
    srv, port = _cut_off_server()
    try:
        client = AgentClient(
            AgentRef(name="pi", url=f"http://127.0.0.1:{port}", key="k"), timeout=5
        )
        with pytest.raises(AgentUnreachable) as e:
            client.request("POST", "/leases/x/nodes/dut/call", {"slot": "flash"})
        assert "IncompleteRead" in str(e.value)
        d = diagnose_exception(e.value, "p", "main", True)
        assert (d.code, d.kind, d.scope) == ("agent_unreachable", "station", "link")
    finally:
        srv.close()
