"""What the TCP API gives a caller with no credentials, once it may face the internet
(decision 0027, section 3)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from hillab.api import limits
from hillab.api.app import create_app, openapi_document
from hillab.home import ApiConfig, Config, HealthConfig
from hillab.sched.daemon import Daemon


@pytest.fixture
def api(home, fake_lab):
    d = Daemon(home, Config(health=HealthConfig(canary_idle=None)), fake_lab, poll=False)
    d.start()
    yield TestClient(create_app(d, tcp=True))
    d.stop()


def test_no_route_map_or_version_over_tcp(api):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert api.get(path).status_code == 404, path
    assert '"paths"' in openapi_document()  # the committed document is still generated


def test_a_body_too_large_is_refused_before_anything_reads_it(api, monkeypatch):
    big = b"x" * (limits.MAX_BODY + 1)
    # said in its Content-Length: refused without a read, credentials or not
    r = api.post("/runs", content=big, headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"].startswith("too_large: ")
    # said only by what it sends (chunked): refused once it passes the cap
    r = api.post("/submit", content=iter([big[: limits.MAX_BODY], b"xx"]))
    assert r.status_code == 413
    # the station proxy's refusals don't read a refused body in full either
    r = api.post("/attempts/a1/stations/lab~s/leases/l1/heartbeat", content=big)
    assert r.status_code == 413


def test_a_small_body_still_reaches_its_route(api):
    assert api.post("/runs", json={"repo": "x"}).status_code == 401  # no token: the route's own


def test_streamed_uploads_are_not_capped_by_the_middleware(api):
    assert limits.STREAMED.match("/attempts/a1/stations/lab~s/artifacts/sha256:abc")
    assert limits.STREAMED.match("/leases/l1/stations/lab~s/artifacts/sha256:abc")
    assert not limits.STREAMED.match("/attempts/a1/stations/lab~s/leases/l1/heartbeat")
    # refused by the proxy's own check (no grant), not by the size cap
    r = api.put(
        "/attempts/a1/stations/lab~s/artifacts/sha256:abc",
        content=b"x" * (limits.MAX_BODY + 1),
        headers={"Authorization": "Bearer nope"},
    )
    assert r.status_code not in (413, 200)


def test_the_coordinator_answers_once_it_has_a_small_request(home, fake_lab):
    """A cancel doesn't use its body. Answering before it arrived closed the connection under it,
    and a caller on Windows could lose the answer. A body too large is still refused unread."""
    import socket

    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    cfg = Config(health=HealthConfig(canary_idle=None), api=ApiConfig(listen=f"127.0.0.1:{port}"))
    d = Daemon(home, cfg, fake_lab, poll=False)
    d.start()

    def headers(path: str, length: int) -> bytes:
        return (
            f"POST {path} HTTP/1.1\r\nHost: lab\r\nConnection: close\r\n"
            f"Content-Type: application/json\r\nContent-Length: {length}\r\n\r\n"
        ).encode()

    try:
        with socket.create_connection(("127.0.0.1", port)) as s:
            s.sendall(headers("/runs/r_x/cancel", 2))
            s.settimeout(1)
            with pytest.raises(TimeoutError):
                s.recv(1)
            s.sendall(b"{}")
            s.settimeout(10)
            assert s.recv(100).startswith(b"HTTP/1.1 401 ")
        with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
            s.sendall(headers("/runs", limits.MAX_BODY + 1))
            assert s.recv(100).startswith(b"HTTP/1.1 413 ")
    finally:
        d.stop()
