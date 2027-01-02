"""Several consoles on a device behind an agent, and through the coordinator's station proxy
(decision 0045)."""

from __future__ import annotations

import contextlib
import os

import pytest

from hillab.api.models import AgentRegistration
from hillab.home import Config, HealthConfig
from hillab.remote import held, protocol
from hillab.remote.agent import AgentError, stations_json
from hillab.remote.client import open_remote_station
from hillab.sched.daemon import Daemon
from hillab.station.drivers.base import DriverError
from hillab.station.drivers.fake import FakeBoard
from hillab.station.inventory import Inventory
from tests.helpers.agent import loopback_agent

LAB = """
lab: bench
stations:
  - id: imx
    devices:
      - target: imx95
        flash: { driver: fake, board: a }
        power: { driver: fake, board: a }
        consoles:
          m7: { driver: fake, board: m7 }
          linux: { driver: fake, board: a, default: true }
"""


@pytest.fixture
def lab(fake_dir, tmp_path):
    FakeBoard("a").reset(responses={"who": "linux here"})
    FakeBoard("m7").reset(responses={"who": "m7 here"})
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "stations.yaml").write_text(LAB)
    return Inventory.load(tmp_path / "lab")


def both(h):
    assert list(h.dut.consoles) == ["linux", "m7"]
    assert h.dut.consoles["linux"] is h.dut.console
    for name, con in h.dut.consoles.items():
        con.send("who\n")
        con.expect(f"{name} here", timeout=10)
        other = "linux" if name == "m7" else "m7"
        assert f"{other} here" not in con.output
    with pytest.raises(DriverError) as e:
        h.dut.consoles["m33"]
    assert e.value.code == "no_console"


def test_through_an_agent(lab, tmp_path):
    with loopback_agent(lab, tmp_path / "lb") as lb:
        att = tmp_path / "att"
        with contextlib.closing(open_remote_station(lb.inventory.get("imx"), att)) as h:
            both(h)
        assert "m7 here" in (att / "console-dut.m7.log").read_text()
        assert "linux here" in (att / "console-dut.log").read_text()


def test_through_the_coordinator(home, lab, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from hillab.cli import app
    from hillab.sched.client import DaemonClient

    # The agent below registers once and sends no heartbeats: on a slow runner the test outlasts
    # the limit, and the coordinator marks the station suspect.
    monkeypatch.setattr(protocol, "LOST_S", 600.0)
    with loopback_agent(lab, tmp_path / "lb") as lb:
        d = Daemon(home, Config(health=HealthConfig(canary_idle=None)), None, poll=False)
        d.start()
        try:
            sent = AgentRegistration(  # as the API reads it
                name=lb.agent.name,
                url=lb.url,
                key=lb.agent.key,
                protocol=protocol.PROTOCOL_VERSION,
                **stations_json(lab.stations),
            )
            d.register_agent(sent.model_dump())
            client = DaemonClient(home)
            res = client.post("/leases", {"selector": "imx", "seconds": 300, "by": "dev"})
            # a holder of an earlier release reads only this
            assert "consoles" not in res["station_config"]["devices"][0]
            st = held.station({**res, "coordinator": f"unix:{home.socket}"})
            with contextlib.closing(open_remote_station(st, open_consoles=False)) as h:
                both(h)
            client.post(f"/leases/{res['lease_id']}/end", {})

            args = ["lab", "console", "imx", "--home", str(home.root)]
            monkeypatch.setitem(os.environ, "HILLAB_HOME", str(home.root))
            r = CliRunner().invoke(app, [*args, "--name", "m7"], input="who\n")
            assert r.exit_code == 0 and "m7 here" in r.stdout, r.output
            assert "[dut m7: fake]" in r.stderr
            r = CliRunner().invoke(app, args, input="who\n")
            assert "linux here" in r.stdout and "its consoles: linux, m7" in r.stderr, r.output
            r = CliRunner().invoke(app, [*args, "--name", "m33"], input="")
            assert r.exit_code == 1 and "no console 'm33'" in r.output

            find = ["lab", "identify", "imx", "--seconds", "1", "--home", str(home.root)]
            r = CliRunner().invoke(app, find)
            assert "fake (now `linux`)" in r.stdout and "fake (now `m7`)" in r.stdout, r.output

            def older(self, lease, role, op, body):
                raise AgentError(404, f"no operation {op!r}")

            monkeypatch.setattr(type(lb.agent), "node_op", older)
            r = CliRunner().invoke(app, find)
            assert r.exit_code == 1 and "update it there" in r.output
        finally:
            d.stop()
