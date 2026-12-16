"""A loopback ``jigworks agent`` for tests: the real HTTP/WebSocket server on 127.0.0.1."""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import uvicorn

from jigworks.remote.agent import Agent, create_agent_app, station_json
from jigworks.remote.registry import write_agent_inventory
from jigworks.remote.tunnel import PING_S, PING_TIMEOUT_S, DialOut, TunnelHub, add_tunnel_route
from jigworks.station.inventory import Inventory
from tests.helpers.netfault import NetFault


@dataclass
class Loopback:
    agent: Agent
    url: str
    inventory_dir: Path  # the coordinator's view: stations with an `agent:` block
    server: uvicorn.Server
    net: NetFault | None = None  # between the coordinator and the agent, when asked for
    hub: Any = None  # the tunnel's hub (a TunnelHub), when the agent dials out

    @property
    def inventory(self) -> Inventory:
        return Inventory.load(self.inventory_dir)


@contextlib.contextmanager
def loopback_agent(
    inventory: Inventory,
    root: Path,
    *,
    name: str = "bench1",
    lost_s: float = 15.0,
    faults: bool = False,
    builds: list[str] | None = None,
    tunnel: bool | None = None,
    runs: list[str] | None = None,
    coordinator: str | None = None,
    sandbox: object | None = None,
) -> Iterator[Loopback]:
    """``builds``: a worker too, running jobs in the home ``root/agent-jigworks``.

    ``tunnel``: the agent dials out to a tunnel hub (D39) and the coordinator reaches it
    through the hub; by default when the suite runs with JIGWORKS_TEST_REMOTE=tunnel. With
    ``faults``, the fault proxy sits on the agent's WebSocket to the hub."""
    if tunnel is None:
        tunnel = os.environ.get("JIGWORKS_TEST_REMOTE") == "tunnel"
    jobs = None
    if builds or runs:
        from jigworks.home import Home
        from jigworks.service.workers.jobs import AgentJobs

        jobs = AgentJobs(
            Home(root / "agent-jigworks").ensure(),
            builds or [],
            lambda d: agent.artifact_path(d),
            runs=runs or [],
            coordinator=coordinator,
            sandbox=sandbox,
        )
    agent = Agent(
        inventory, root / "agent-home", root / "agent-locks", name=name, lost_s=lost_s, jobs=jobs
    )
    app = create_agent_app(agent)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off")
    )
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "agent did not start"
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    agent.start_expiry()
    hub = dial = None
    if tunnel:
        hub = tunnel_hub()
        net = NetFault("127.0.0.1", hub.port) if faults else None
        dial = DialOut(net.url if net else hub.url, name, "", port)
        dial.start()
        deadline = time.monotonic() + 10
        while (reach := hub.hub.url(name)) is None:
            assert time.monotonic() < deadline, "the agent's tunnel didn't connect"
            time.sleep(0.02)
    else:
        net = NetFault("127.0.0.1", port) if faults else None
        reach = net.url if net else url
    out = root / "coordinator-agents"
    write_agent_inventory(
        out,
        {
            "name": name,
            "url": reach,
            "key": agent.key,
            "stations": [station_json(s) for s in inventory.stations],
        },
    )
    try:
        yield Loopback(agent, url, out, server, net, hub.hub if hub is not None else None)
    finally:
        if net is not None:
            net.close()
        if dial is not None:
            dial.stop()
        agent.stop()
        server.should_exit = True
        t.join(timeout=10)
        if hub is not None:
            hub.stop()


@dataclass
class HubServer:
    hub: TunnelHub
    server: uvicorn.Server
    thread: threading.Thread
    port: int

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


def tunnel_hub() -> HubServer:
    """A coordinator's tunnel endpoint alone: ``/agents/{name}/tunnel`` on 127.0.0.1."""
    from fastapi import FastAPI

    app = FastAPI()
    hub = TunnelHub()
    add_tunnel_route(app, lambda: hub, lambda ws: None)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=0,
            log_level="warning",
            lifespan="off",
            ws_ping_interval=PING_S,  # as the daemon's API
            ws_ping_timeout=PING_TIMEOUT_S,
        )
    )
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "tunnel hub did not start"
        time.sleep(0.02)
    return HubServer(hub, server, t, server.servers[0].sockets[0].getsockname()[1])
