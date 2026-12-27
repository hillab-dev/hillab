"""Agents that dial out (D39): the tunnel, its registration, auth and reconnects."""

from __future__ import annotations

import hashlib
import os
import socket
import socketserver
import threading
import time

import pytest

from hillab.api.tokens import TokenRegistry
from hillab.home import ApiConfig, Config, HealthConfig
from hillab.plan.compile import Filters
from hillab.remote import protocol
from hillab.remote.agent import station_json
from hillab.remote.tunnel import DialOut
from hillab.sched.daemon import Daemon
from hillab.sched.engine import RunRequest
from hillab.station.inventory import Inventory
from tests.conftest import FIXTURES
from tests.helpers.agent import loopback_agent, tunnel_hub
from tests.helpers.netfault import NetFault
from tests.helpers.ports import free_port


@pytest.fixture
def local_lab(fake_lab):
    return Inventory.load(FIXTURES / "fake_lab")


def _wait(cond, timeout: float = 10.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


class _Blob(socketserver.ThreadingTCPServer):
    """A local service behind a tunnel: sends ``size`` bytes on connect, or echoes them back."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, payload: bytes, echo: bool):
        self.payload, self.echo = payload, echo

        class Handler(socketserver.BaseRequestHandler):
            def handle(h) -> None:  # type: ignore[override]
                if self.echo:
                    while data := h.request.recv(65536):
                        h.request.sendall(data)
                else:
                    h.request.sendall(self.payload)
                h.request.shutdown(socket.SHUT_WR)

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def port(self) -> int:
        return self.server_address[1]


def test_the_tunnel_carries_large_streams_both_ways():
    payload = os.urandom(16 * 1024 * 1024 + 123)
    hub = tunnel_hub()
    blob, echo = _Blob(payload, echo=False), _Blob(b"", echo=True)
    dials = [DialOut(hub.url, "down", "", blob.port), DialOut(hub.url, "up", "", echo.port)]
    try:
        for d in dials:
            d.start()
        _wait(lambda: hub.hub.url("down") and hub.hub.url("up"), what="both tunnels")
        with socket.create_connection(_through_port(hub.hub.url("down")), timeout=30) as s:
            got = bytearray()
            while data := s.recv(1 << 20):
                got += data
        assert hashlib.sha256(got).digest() == hashlib.sha256(payload).digest()

        with socket.create_connection(_through_port(hub.hub.url("up")), timeout=30) as s:
            back = bytearray()

            def read() -> None:
                while data := s.recv(1 << 20):
                    back.extend(data)

            reader = threading.Thread(target=read)
            reader.start()
            s.sendall(payload)
            s.shutdown(socket.SHUT_WR)  # EOF travels through the tunnel; the echo ends
            reader.join(timeout=60)
        assert hashlib.sha256(back).digest() == hashlib.sha256(payload).digest()
    finally:
        for d in dials:
            d.stop()
        hub.stop()
        blob.shutdown()
        echo.shutdown()


def test_the_agent_reconnects_and_keeps_its_url():
    hub = tunnel_hub()
    echo = _Blob(b"", echo=True)
    net = NetFault("127.0.0.1", hub.port)
    dial = DialOut(net.url, "bench", "", echo.port)
    try:
        dial.start()
        _wait(lambda: hub.hub.url("bench"), what="the tunnel")
        first = hub.hub.url("bench")
        net.set("drop")  # the link goes: the tunnel closes, connections through it fail
        _wait(lambda: hub.hub.url("bench") is None, what="the tunnel to close")
        with socket.create_connection(_through_port(first), timeout=5) as s:
            assert s.recv(1) == b""  # accepted on the coordinator, closed: no agent behind it
        net.set("ok")
        _wait(lambda: hub.hub.url("bench"), timeout=20, what="the agent to reconnect")
        assert hub.hub.url("bench") == first
        with socket.create_connection(_through_port(first), timeout=5) as s:
            s.sendall(b"ping")
            assert s.recv(4) == b"ping"
    finally:
        dial.stop()
        net.close()
        hub.stop()
        echo.shutdown()


def _through_port(url: str | None) -> tuple[str, int]:
    assert url is not None
    host, port = url.removeprefix("http://").split(":")
    return host, int(port)


def _daemon(home, port: int) -> Daemon:
    cfg = Config(health=HealthConfig(canary_idle=None), api=ApiConfig(listen=f"127.0.0.1:{port}"))
    return Daemon(home, cfg, None, poll=False)


def test_a_dialing_out_agent_registers_and_runs_jobs(project, home, local_lab, tmp_path):
    from hillab.sched.client import DaemonClient

    _, token = TokenRegistry(home.tokens).create("bench", ["agent"])
    port = free_port()
    coordinator = f"http://127.0.0.1:{port}"
    d = _daemon(home, port)
    d.start()
    with loopback_agent(local_lab, tmp_path / "lb", tunnel=False) as lb:
        agent_port = int(lb.url.rsplit(":", 1)[1])
        dial = DialOut(coordinator, lb.agent.name, token, agent_port)
        try:
            body = {
                "name": lb.agent.name,
                "url": "tunnel",
                "key": lb.agent.key,
                "protocol": protocol.PROTOCOL_VERSION,
                "stations": [station_json(s) for s in local_lab.stations],
            }
            with pytest.raises(ValueError, match=r"tunnel .* isn't connected"):
                d.register_agent(body)  # the agent registers once its tunnel is up
            dial.start()
            _wait(lambda: d.tunnels.url(lb.agent.name), what="the tunnel")
            d.register_agent(body)
            st = d.agents[lb.agent.name]
            assert st.tunnel and st.url == d.tunnels.url(lb.agent.name)
            assert st.url.startswith("http://127.0.0.1:")  # the coordinator's own localhost
            run = DaemonClient(home).submit_and_follow(
                RunRequest(plan_root=project, filters=Filters(kinds=["hardware"])),
                lambda k, data: None,
            )
            assert run["outcome"] == "passed", run
            assert DaemonClient(home).get("/status")["agents"][lb.agent.name]["tunnel"] is True
        finally:
            dial.stop()
            d.stop()


def test_the_tunnel_needs_an_agent_token(home):
    from websockets.exceptions import InvalidStatus
    from websockets.sync.client import connect

    store = TokenRegistry(home.tokens)
    _, agent = store.create("bench", ["agent"])
    _, reader = store.create("viewer", ["read"])
    port = free_port()
    d = _daemon(home, port)
    d.start()
    try:
        url = f"ws://127.0.0.1:{port}/agents/bench/tunnel"
        for headers in ({}, {"Authorization": f"Bearer {reader}"}):
            with pytest.raises(InvalidStatus), connect(url, additional_headers=headers):
                pass
        assert d.tunnels.url("bench") is None
        with connect(url, additional_headers={"Authorization": f"Bearer {agent}"}):
            _wait(lambda: d.tunnels.url("bench"), what="the tunnel")
    finally:
        d.stop()


@pytest.mark.parametrize("how", ["revoked", "expired"])
def test_a_tunnel_ends_with_its_token(home, how):
    """The token is checked when the tunnel opens, and a tunnel stays open for weeks: revoking
    the token, or its expiry, closes it, and it can't be opened again."""
    from websockets.exceptions import ConnectionClosed, InvalidStatus
    from websockets.sync.client import connect

    store = TokenRegistry(home.tokens)
    entry, bad = store.create("bench", ["agent"])
    _, good = store.create("other", ["agent"])
    port = free_port()
    d = _daemon(home, port)
    d.start()

    def tunnel(name: str, secret: str):
        return connect(
            f"ws://127.0.0.1:{port}/agents/{name}/tunnel",
            additional_headers={"Authorization": f"Bearer {secret}"},
        )

    try:
        with tunnel("bench", bad) as ws, tunnel("other", good):
            _wait(lambda: d.tunnels.url("bench") and d.tunnels.url("other"), what="the tunnels")
            d.register_agent(
                {
                    "name": "bench",
                    "url": "tunnel",
                    "key": "k" * 16,
                    "protocol": protocol.PROTOCOL_VERSION,
                }
            )
            if how == "revoked":
                assert store.revoke(entry.id)
            else:  # its date passes now, not after a delay that a slow machine can outlast
                with store._change() as data:
                    token = next(t for t in data.tokens if t.id == entry.id)
                    token.expires_at = "2020-01-01T00:00:00+00:00"
            _wait(lambda: d.tunnels.url("bench") is None, timeout=15, what="the tunnel's end")
            with pytest.raises(ConnectionClosed):
                while True:
                    ws.recv(timeout=5)
            assert d.agents["bench"].link() == "lost"  # at once: no job is sent to it
            assert d.tunnels.url("other") is not None
            with pytest.raises(InvalidStatus), tunnel("bench", bad):
                pass
    finally:
        d.stop()
