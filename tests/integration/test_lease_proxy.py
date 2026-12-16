"""Decision 0022, section 2: an interactive lease's holder drives its station through the
daemon's station proxy, with the lease's own token, from any machine; nothing else, and
nothing once the lease has ended."""

from __future__ import annotations

import json

import pytest

from jigworks.home import Config, HealthConfig
from jigworks.remote import protocol
from jigworks.remote.agent import station_json
from jigworks.remote.client import AgentClient, open_remote_station, unix_url
from jigworks.sched.daemon import Daemon
from jigworks.station.drivers.base import DriverError, FlashImage
from jigworks.station.inventory import AgentRef, Inventory, Station
from tests.conftest import FIXTURES, REMOTE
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


# ------------------------------------------------------------------ step 3: laptop leases
def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def coordinator(home, local_lab, tmp_path, monkeypatch):
    """A coordinator on TCP whose stations an agent serves, and a token that may lease."""
    from jigworks.api.tokens import TokenRegistry
    from jigworks.home import ApiConfig

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _, secret = TokenRegistry(home.tokens).create("dev", ["lab", "read"])
    monkeypatch.setenv("JIGWORKS_TOKEN", secret)
    port = _free_port()
    cfg = Config(health=HealthConfig(canary_idle=None), api=ApiConfig(listen=f"127.0.0.1:{port}"))
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, cfg, None, poll=False)
        d.start()
        try:
            d.register_agent(_registration(lb, local_lab))
            canaries: list[str] = []
            real = d.health.teardown_reflash

            def counted(sid, why="teardown"):
                canaries.append(sid)
                return real(sid, why)

            d.health.teardown_reflash = counted
            yield d, f"http://127.0.0.1:{port}", canaries
        finally:
            d.stop()


def test_lab_lease_from_another_machine_drives_the_station_and_canaries_only_after_a_flash(
    coordinator, tmp_path
):
    from typer.testing import CliRunner

    from jigworks.cli import app as cli
    from jigworks.remote import held

    _, url, canaries = coordinator
    laptop = ["--home", str(tmp_path / "laptop")]
    seen = tmp_path / "seen.json"
    look = (
        "import json; from jigworks.remote import held; "
        f"open({str(seen)!r}, 'w').write(json.dumps([h['station'] for h in held.held()])); "
        "dut.power.cycle(); assert dut.console.is_open"
    )
    r = CliRunner().invoke(cli, ["lab", "lease", "nrf-a", "--url", url, "-c", look, *laptop])
    assert r.exit_code == 0, r.output
    assert json.loads(seen.read_text()) == ["fake-bench/nrf-a"]  # recorded while held
    assert held.held() == [] and "now ready" in r.output
    assert canaries == []  # it only watched and cycled power: no canary

    image = FIXTURES / "fake_lab" / "canaries" / "nrf52840dk.hex"
    r = CliRunner().invoke(
        cli, ["lab", "lease", "nrf-a", "--url", url, "-c", f"flash({str(image)!r})", *laptop]
    )
    assert r.exit_code == 0, r.output
    assert canaries == ["fake-bench/nrf-a"]  # it flashed: the canary puts the station right


def test_a_proxy_lease_ends_when_idle(coordinator, monkeypatch):
    import time

    from jigworks.sched.client import DaemonClient

    d, _, _ = coordinator
    d.config.leases.idle = "1s"
    d.lease_sweep_s = 0.2
    client = DaemonClient(d.home)
    idle = client.post("/leases", {"selector": "nrf-a", "seconds": 300, "via_proxy": True})
    busy = client.post("/leases", {"selector": "nrf-b", "seconds": 300})  # not through the proxy
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and d.lease_station(idle["lease_id"]) is not None:
        time.sleep(0.2)
    assert d.lease_station(idle["lease_id"]) is None
    assert d.lease_station(busy["lease_id"]) == "fake-bench/nrf-b"


@pytest.mark.skipif(REMOTE, reason="the boards are behind an agent in remote mode")
def test_a_proxy_lease_on_a_station_the_coordinator_serves_is_refused(home, fake_lab):
    from jigworks.sched.client import DaemonClient, DaemonError

    d = Daemon(home, Config(health=HealthConfig(canary_idle=None)), fake_lab, poll=False)
    d.start()
    try:
        client = DaemonClient(home)
        with pytest.raises(DaemonError, match="served by the coordinator itself"):
            client.post("/leases", {"selector": "nrf-a", "seconds": 60, "via_proxy": True})
        assert d.stations is not None and d.stations.state("fake-bench/nrf-a") == "ready"
    finally:
        d.stop()


def test_held_leases_are_private_and_forgotten_with_their_holder(tmp_path, monkeypatch):
    import os
    import stat

    from jigworks.remote import held

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    p = held.record(
        {"lease_id": "L1", "station": "lab/a", "coordinator": "https://c", "token": "t"}
    )
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert held.find("a")["lease_id"] == "L1" and held.find("lab/a", "https://c")
    assert held.find("a", "https://other") is None
    got = json.loads(p.read_text())
    p.write_text(json.dumps({**got, "pid": 2**22 + 12345}))  # a holder that has gone
    assert held.held() == [] and not p.exists()
