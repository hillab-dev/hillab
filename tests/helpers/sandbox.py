"""A sandboxed worker for tests (decision 0015): the real path (the relay's socket, no token in
the attempt, records as data) with a fake sandbox that runs the attempt without a container,
and the daemon's station proxy alone for engine-level tests."""

from __future__ import annotations

import contextlib
import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI

from jigworks.home import SandboxConfig
from jigworks.remote.workerclient import WorkerClient
from jigworks.service.workers.grants import Grants
from jigworks.service.workers.proxy import add_station_proxy
from jigworks.service.workers.sandbox import Prepared, Sandbox
from jigworks.station.inventory import Inventory
from tests.helpers.agent import loopback_agent


class FakeBackend:
    """A backend with no isolation (the Backend interface alone, decision 0015 section 6):
    the attempt runs as a plain child, its stations through the relay."""

    name = "fake"

    def __init__(self) -> None:
        self.argvs: list[list[str]] = []
        self.builds: list[dict[str, Any]] = []

    def check(self) -> None:
        pass

    def prepare(self, image: str, *, jigworks: bool) -> Prepared:
        return Prepared("fake-image", image)

    def adopt(self, image: str) -> Prepared:
        return Prepared(image, image)

    def command(self, prep: Prepared, name: str, inner: list[str], **kw: Any) -> list[str]:
        if kw.get("workdir") is not None:  # a build
            self.builds.append(
                {"argv": inner, "rw": list(kw["rw"]), "ro": list(kw["ro"]), "env": kw["env"]}
            )
            return inner
        self.argvs.append(inner)
        return [sys.executable if inner[0] == "python3" else inner[0], *inner[1:]]

    def register(self, name: str, ledger: Path) -> None:
        pass

    def describe(self, prep: Prepared) -> dict[str, Any]:
        return {"backend": self.name, "engine": "fake", "image": prep.base}


class FakeSandbox(Sandbox):
    def __init__(self, home: Path):
        super().__init__("fake", SandboxConfig(default_image="fake-default"), home, FakeBackend())

    def socket_inside(self, relay_dir: Path) -> str:
        return str(relay_dir / "coordinator.sock")

    def runtime_for(self, runtime: Any, system: str | None = None) -> Any:
        from jigworks.plan.models import ContainerRuntime

        return ContainerRuntime(image="fake-image", engine="docker")  # the stub's (stub_engine)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def proxy_server(grants: Grants) -> Iterator[str]:
    """The daemon's station proxy alone, on 127.0.0.1: its URL."""
    app = FastAPI()
    add_station_proxy(app, lambda: grants)
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    )
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "the proxy did not start"
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        t.join(timeout=10)


@contextlib.contextmanager
def sandboxed_worker(root: Path, coordinator: str, name: str = "sbx") -> Iterator[Any]:
    """A worker that takes tests and sims, untrusted ones in a FakeSandbox."""
    sb = FakeSandbox(root / "sandbox-home")
    with loopback_agent(
        Inventory(),
        root,
        name=name,
        tunnel=False,
        runs=["tests", "sims"],
        builds=["command"],
        coordinator=coordinator,
        sandbox=sb,
    ) as lb:
        lb.sandbox = sb  # type: ignore[attr-defined]
        yield lb


@contextlib.contextmanager
def stub_engine(root: Path) -> Iterator[Path]:
    """A ``docker`` on PATH that does nothing: a FakeSandbox's builds go through the runner's
    container path, whose engine is only asked ``info`` and ``rm`` there."""
    import os

    bin_dir = root / "stub-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "docker").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "docker").chmod(0o755)
    old = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{old}"
    try:
        yield bin_dir
    finally:
        os.environ["PATH"] = old


@contextlib.contextmanager
def engine_kwargs(root: Path) -> Iterator[dict[str, Any]]:
    """Engine keyword arguments with a station proxy and a sandboxed worker: an engine-level
    test of untrusted runs (they never run on the coordinator)."""
    grants = Grants()
    with (
        stub_engine(root),
        proxy_server(grants) as url,
        sandboxed_worker(root / "worker", url) as lb,
    ):
        worker = WorkerClient(
            lb.agent.name, lb.url, lb.agent.key, ["command"], [], ["tests", "sims"], "fake"
        )
        yield {
            "grants": grants,
            "proxy_url": url,
            "connected_workers": lambda: [worker],
            "worker": lb,
        }


def register_worker(d: Any, lb: Any, runs: tuple[str, ...] = ("tests", "sims")) -> None:
    """Register a sandboxed loopback worker with a daemon (as its heartbeat would)."""
    from jigworks.remote import protocol

    d.register_agent(
        {
            "name": lb.agent.name,
            "url": lb.url,
            "key": lb.agent.key,
            "protocol": protocol.PROTOCOL_VERSION,
            "stations": [],
            "runs": list(runs),
            "builds": ["command"],
            "sandbox": "fake",
        }
    )
