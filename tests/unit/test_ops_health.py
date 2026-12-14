"""Readiness, sd_notify and the health routes (decision 0017, sections 3.5-3.6)."""

from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from jigworks import audit, ops
from jigworks.api.app import create_app
from jigworks.audit.sink import FileSink
from jigworks.cli import app
from jigworks.home import AuditConfig, Config
from jigworks.ops import health
from jigworks.records.index import Index
from jigworks.util import sdnotify


def fake_daemon(tmp_path: Path, *, audit_on: bool = False, index: Any = None) -> Any:
    return SimpleNamespace(
        home=SimpleNamespace(tokens=tmp_path / "tokens.json", root=tmp_path),
        config=Config(audit=AuditConfig(enabled=audit_on)),
        stop_event=threading.Event(),
        index=index if index is not None else Index(":memory:"),
    )


# ------------------------------------------------------------------ readiness
def test_starting_ready_and_stopping(tmp_path):
    d = fake_daemon(tmp_path)
    assert health.readiness(d) == ["starting"] and health.healthy(d)
    ops.ready(d)
    assert health.readiness(d) == [] and health.healthy(d)
    d.stop_event.set()  # SIGTERM, before stop() runs
    assert health.readiness(d) == ["stopping"] and not health.healthy(d)
    d.stop_event.clear()
    ops.stopping(d)
    assert health.readiness(d) == ["stopping"] and not health.healthy(d)


class BrokenEngine:
    def connect(self) -> Any:
        raise OSError("connection refused")


class SlowEngine:
    def connect(self) -> Any:
        time.sleep(1.0)
        raise OSError("late")


def test_a_broken_or_slow_index_is_not_ready(tmp_path):
    d = fake_daemon(tmp_path, index=SimpleNamespace(engine=BrokenEngine()))
    ops.ready(d)
    assert health.readiness(d) == ["index"]
    d.index = SimpleNamespace(engine=SlowEngine())
    t0 = time.monotonic()
    assert not health.index_ok(d, slow_s=0.2)
    assert time.monotonic() - t0 < 0.9  # the probe doesn't wait for a hung database
    d.index = None
    assert health.readiness(d) == ["index"]


def test_an_audit_sink_that_cannot_write_is_not_ready(tmp_path):
    d = fake_daemon(tmp_path, audit_on=True)
    ops.ready(d)
    assert health.readiness(d) == ["audit"]  # on, but nothing installed
    adir = tmp_path / "audit"
    with audit.installed(FileSink(adir)):
        assert health.readiness(d) == []  # not made yet: the home lets it make it
        adir.mkdir()
        assert health.readiness(d) == []
        if os.geteuid() == 0:
            pytest.skip("root writes anywhere")
        os.chmod(adir, 0o500)
        try:
            assert health.readiness(d) == ["audit"]
        finally:
            os.chmod(adir, 0o700)


# ------------------------------------------------------------------ sd_notify
def test_sd_notify_sends_a_datagram(tmp_path, monkeypatch):
    short = Path(tempfile.mkdtemp(prefix="jw-", dir="/tmp"))  # sun_path is ~104 bytes
    path = short / "notify"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind(str(path))
        s.settimeout(5)
        monkeypatch.setenv("NOTIFY_SOCKET", str(path))
        d = fake_daemon(tmp_path)
        ops.ready(d)
        assert s.recv(100) == b"READY=1"
        ops.stopping(d)
        assert s.recv(100) == b"STOPPING=1"
        assert sdnotify.notify("STATUS=hi")
        assert s.recv(100) == b"STATUS=hi"
    path.unlink()
    short.rmdir()


@pytest.mark.skipif(sys.platform != "linux", reason="abstract sockets are Linux's")
def test_sd_notify_to_an_abstract_socket(monkeypatch):
    name = f"jigworks-test-{os.getpid()}"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind("\0" + name)
        s.settimeout(5)
        monkeypatch.setenv("NOTIFY_SOCKET", "@" + name)
        assert sdnotify.notify("READY=1")
        assert s.recv(100) == b"READY=1"


def test_sd_notify_without_a_socket_does_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert not sdnotify.notify("READY=1")
    monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "nobody-listens"))
    assert not sdnotify.notify("READY=1")
    monkeypatch.setenv("NOTIFY_SOCKET", "relative")
    assert not sdnotify.notify("READY=1")


# ------------------------------------------------------------------ the routes
@pytest.mark.parametrize("tcp", [True, False])
def test_the_health_routes_are_public_with_codes_only(tmp_path, tcp):
    d = fake_daemon(tmp_path)
    c = TestClient(create_app(d, tcp=tcp))
    r = c.get("/healthz")
    assert r.status_code == 200 and r.json() == {"ok": True}
    r = c.get("/readyz")
    assert r.status_code == 503 and r.json() == {"ready": False, "failing": ["starting"]}
    ops.ready(d)
    r = c.get("/readyz")
    assert r.status_code == 200 and r.json() == {"ready": True, "failing": []}
    d.index = SimpleNamespace(engine=BrokenEngine())
    r = c.get("/readyz")
    assert r.status_code == 503 and r.json() == {"ready": False, "failing": ["index"]}
    assert "refused" not in r.text  # the error stays in the log
    d.stop_event.set()
    assert c.get("/healthz").status_code == 503
    assert c.get("/healthz").json() == {"ok": False}


# ------------------------------------------------------------------ jigworks health
def test_health_cli_without_a_daemon_exits_1(tmp_path):
    r = CliRunner().invoke(app, ["health", "--home", str(tmp_path), "--ready"])
    assert r.exit_code == 1 and "unreachable" in r.output
    r = CliRunner().invoke(app, ["health", "--url", "http://127.0.0.1:9", "--json"])
    assert r.exit_code == 1 and '"status": 0' in r.output
