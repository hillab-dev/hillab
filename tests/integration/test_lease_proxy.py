"""Decision 0022, section 2: an interactive lease's holder drives its station through the
daemon's station proxy, with the lease's own token, from any machine; nothing else, and
nothing once the lease has ended."""

from __future__ import annotations

import pytest

from jigworks.home import Config, HealthConfig
from jigworks.remote import protocol
from jigworks.remote.agent import station_json
from jigworks.remote.client import AgentClient, open_remote_station, unix_url
from jigworks.sched.daemon import Daemon
from jigworks.station.drivers.base import DriverError, FlashImage
from jigworks.station.inventory import AgentRef, Inventory, Station
from tests.conftest import FIXTURES
from tests.helpers.agent import loopback_agent


@pytest.fixture
def local_lab(fake_lab):
    return Inventory.load(FIXTURES / "fake_lab")


def _registration(lb, inv) -> dict:
    return {
        "name": lb.agent.name,
        "url": lb.url,
        "key": lb.agent.key,
        "protocol": protocol.PROTOCOL_VERSION,
        "stations": [station_json(s) for s in inv.stations],
    }


def _held(home, res: dict) -> Station:
    """The station as the lease's holder opens it: through the proxy, with the lease's token."""
    ref = AgentRef(name="coordinator", url=unix_url(home.socket, res["proxy"]), key=res["token"])
    return Station.model_validate(res["station_config"]).with_agent(ref)


def test_a_lease_holder_drives_its_station_through_the_proxy(home, local_lab, tmp_path):
    from jigworks.sched.client import DaemonClient

    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, Config(health=HealthConfig(canary_idle=None)), None, poll=False)
        d.start()
        try:
            d.register_agent(_registration(lb, local_lab))
            client = DaemonClient(home)
            res = client.post("/leases", {"selector": "nrf-a", "seconds": 300, "by": "dev"})
            lid = res["lease_id"]
            assert res["token"] and res["proxy"] == f"/leases/{lid}/stations/fake-bench~nrf-a"
            # the holder sees drivers by name, not their settings
            assert res["station_config"]["devices"][0]["power"] == {"driver": "fake"}

            h = open_remote_station(_held(home, res), tmp_path / "att", holder="dev")
            try:
                h.dut.power.cycle()
                image = FIXTURES / "fake_lab" / "canaries" / "nrf52840dk.hex"
                h.dut.flash(FlashImage.from_file(image))
                h.dut.console.expect("Booting Zephyr", timeout="5s")
            finally:
                h.close()
            grant = d.lease_grants.get(lid)
            assert grant is not None and grant.changed  # it flashed: the canary runs at the end

            # the token is good for its own station only
            other = {**res, "proxy": f"/leases/{lid}/stations/fake-bench~nrf-b"}
            with pytest.raises(DriverError) as e:
                AgentClient(_held(home, other).agent).request(
                    "POST", "/leases", {"station": "fake-bench/nrf-b"}
                )
            assert e.value.code == "not_leased"

            # an agent lease left open is ended with the lease; then the token is dead
            st = _held(home, res)
            assert st.agent is not None
            AgentClient(st.agent).request("POST", "/leases", {"station": "fake-bench/nrf-a"})
            assert lb.agent.leases
            ended = client.post(f"/leases/{lid}/end", {})
            assert ended["state"] == "ready" and not lb.agent.leases
            with pytest.raises(DriverError) as e:
                AgentClient(st.agent).request("POST", "/leases", {"station": "fake-bench/nrf-a"})
            assert e.value.code == "lease_revoked"  # 410: the client's name for it
        finally:
            d.stop()
