"""Decision 0022, section 2: an interactive lease's holder drives its station through the
daemon's station proxy, with the lease's own token, from any machine; nothing else, and
nothing once the lease has ended."""

from __future__ import annotations

import contextlib
import json
import os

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
    with _serve(home, local_lab, tmp_path, monkeypatch) as got:
        yield got


@contextlib.contextmanager
def _serve(home, local_lab, tmp_path, monkeypatch):
    from jigworks.api.tokens import TokenRegistry
    from jigworks.home import ApiConfig

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _, secret = TokenRegistry(home.tokens).create("dev", ["lab", "read"])
    monkeypatch.setenv("JIGWORKS_TOKEN", secret)
    port = _free_port()
    cfg = Config(health=HealthConfig(canary_idle=None), api=ApiConfig(listen=f"127.0.0.1:{port}"))
    # an agent quick to give up on a lease without heartbeats: the coordinator must keep them
    with loopback_agent(local_lab, tmp_path / "lb", lost_s=4.0) as lb:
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
            d.test_agent = lb  # type: ignore[attr-defined]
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


# ------------------------------------------------------------------ step 4: the commands
def _hold(url: str) -> dict:
    """What `lab lease --url --hold` does before it waits: lease, and record it as held."""
    import time

    from jigworks.remote import held
    from jigworks.sched.client import DaemonClient

    c = DaemonClient(None, url=url, token=os.environ["JIGWORKS_TOKEN"])
    res = c.post("/leases", {"selector": "nrf-a", "seconds": 300, "via_proxy": True})
    rec = {
        "lease_id": res["lease_id"],
        "station": res["station"],
        "coordinator": url,
        "token": res["token"],
        "proxy": res["proxy"],
        "agent": res["agent"],
        "station_config": res["station_config"],
        "until": time.time() + 300,
    }
    held.record(rec)
    return rec


def _lab(*args: str, input: str | None = None):
    from typer.testing import CliRunner

    from jigworks.cli import app as cli

    return CliRunner().invoke(cli, ["lab", *args], input=input)


def test_commands_from_other_terminals_share_the_held_lease(coordinator, tmp_path):
    import time

    from jigworks.sched.client import DaemonClient

    d, url, canaries = coordinator
    lb = d.test_agent
    rec = _hold(url)
    r = _lab("power", "nrf-a", "on", "--url", url)
    assert r.exit_code == 0, r.output
    assert len(lb.agent.leases) == 1  # kept open for the next command: the board stays on
    time.sleep(6)  # past the agent's lost_s: the coordinator heartbeats it meanwhile
    assert len(lb.agent.leases) == 1

    image = FIXTURES / "fake_lab" / "canaries" / "nrf52840dk.hex"
    r = _lab("flash", "nrf-a", str(image))  # the held lease, found without --url
    assert r.exit_code == 0 and "flashed nrf52840dk.hex" in r.output, r.output
    from jigworks.station.drivers.fake import FakeBoard

    FakeBoard("nrf-a").update(responses={"ping": "pong"})
    log = tmp_path / "console.txt"
    r = _lab("console", "nrf-a", "--log", str(log), input="ping\n")
    assert r.exit_code == 0, r.output
    assert "pong" in r.output and "pong" in log.read_text()
    r = _lab("reset", "nrf-a")
    assert r.exit_code == 0, r.output
    assert len(lb.agent.leases) == 1

    c = DaemonClient(None, url=url, token=os.environ["JIGWORKS_TOKEN"])
    assert c.post(f"/leases/{rec['lease_id']}/end", {})["state"] == "ready"
    assert not lb.agent.leases and canaries == ["fake-bench/nrf-a"]


def test_without_a_held_lease_flash_refuses_and_power_takes_a_short_one(coordinator):
    d, url, canaries = coordinator
    image = FIXTURES / "fake_lab" / "canaries" / "nrf52840dk.hex"
    r = _lab("flash", "nrf-a", str(image), "--url", url)
    assert r.exit_code == 1 and "hold one first" in r.output
    r = _lab("power", "nrf-a", "cycle", "--url", url)
    assert r.exit_code == 0, r.output
    assert "lease ended, now ready" in r.output and canaries == []
    assert d.stations.state("fake-bench/nrf-a") == "ready"
    assert not d.test_agent.agent.leases


# ------------------------------------------------------------------ step 5: forwarding
@pytest.fixture
def echo():
    """A TCP echo server, standing in for the board's sshd; yields its port."""
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return

            def one(c=conn) -> None:
                with c:
                    while data := c.recv(4096):
                        c.sendall(data)

            threading.Thread(target=one, daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    yield srv.getsockname()[1]
    srv.close()


@pytest.fixture
def forwarding(home, fake_lab, echo, tmp_path, monkeypatch):
    """The coordinator, its nrf-a allowing forwards to the echo server's port."""
    import json
    import shutil

    from jigworks.util.yamlio import load_yaml

    lab = tmp_path / "fwd_lab"
    shutil.copytree(FIXTURES / "fake_lab", lab)
    doc = load_yaml(lab / "stations.yaml").data
    doc["stations"][0]["devices"][0]["forward"] = {"address": "127.0.0.1", "ports": [echo]}
    (lab / "stations.yaml").write_text(json.dumps(doc))  # JSON is YAML
    with _serve(home, Inventory.load(lab), tmp_path, monkeypatch) as got:
        yield got


def test_a_forward_carries_tcp_to_an_allowed_port_and_nothing_else(forwarding, echo):
    import asyncio
    import socket
    import threading

    from jigworks.cli.lab_drive import serve_forward
    from jigworks.remote import held
    from jigworks.remote.client import open_remote_station

    d, url, canaries = forwarding
    rec = _hold(url)
    h = open_remote_station(held.station(rec), open_consoles=False, holder="dev")
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    try:
        ok, bad = _free_port(), _free_port()
        for remote, local in ((echo, ok), (echo + 1, bad)):
            asyncio.run_coroutine_threadsafe(
                serve_forward(h.lease.client, h.lease.id, "dut", remote, local), loop
            ).result(10)
        with socket.create_connection(("127.0.0.1", ok), timeout=10) as c:
            c.sendall(b"hello board")
            assert c.recv(100) == b"hello board"
        with socket.create_connection(("127.0.0.1", bad), timeout=10) as c:
            assert c.recv(100) == b""  # refused: the port isn't in the inventory's forward
        grant = d.lease_grants.get(rec["lease_id"])
        assert grant is not None and grant.changed  # forwarded: the canary runs at the end
    finally:
        h.close()
        loop.call_soon_threadsafe(loop.stop)
    from jigworks.sched.client import DaemonClient

    c = DaemonClient(None, url=url, token=os.environ["JIGWORKS_TOKEN"])
    c.post(f"/leases/{rec['lease_id']}/end", {})
    assert canaries == ["fake-bench/nrf-a"]


def test_forward_settings_are_checked():
    from pydantic import ValidationError

    from jigworks.station.inventory import Forward

    assert Forward.model_validate({"ports": [22]}).address == "link"
    assert Forward.model_validate({"address": "fe80::1%usb0", "ports": [22]})
    for bad in ({"ports": []}, {"ports": [0]}, {"address": "board.local", "ports": [22]}):
        with pytest.raises(ValidationError):
            Forward.model_validate(bad)


def test_lab_flash_sends_a_disk_images_block_map(tmp_path):
    from jigworks.cli.lab_drive import _image

    disk = tmp_path / "core-image.wic.zst"
    disk.write_bytes(b"x")
    assert sorted(_image(disk).files) == ["core-image.wic.zst"]
    (tmp_path / "core-image.wic.bmap").write_text("<bmap/>")
    assert sorted(_image(disk).files) == ["core-image.wic.bmap", "core-image.wic.zst"]
    hexfile = tmp_path / "zephyr.hex"
    hexfile.write_text(":00000001FF\n")
    assert sorted(_image(hexfile).files) == ["zephyr.hex"]


# ------------------------------------------------------------------ from the M3 review
def test_what_counts_as_changing_the_board():
    from jigworks.remote.proxy import _changes

    def call(slot, op):
        return json.dumps({"slot": slot, "op": op}).encode()

    assert _changes("nodes/dut/call", call("flash", "flash"))
    assert _changes("nodes/dut/call", call("flash", "erase"))
    assert not _changes("nodes/dut/call", call("flash", "reset"))
    assert not _changes("nodes/dut/call", call("power", "cycle"))
    assert _changes("nodes/dut/oeqa", b"{}")  # installs and writes on the board
    assert not _changes("nodes/dut/self_check", b"{}")
    assert not _changes("instruments/meter-a/call", b"{}")
    assert not _changes("heartbeat", b"{}")


def test_a_bad_idle_setting_is_refused_when_the_config_loads():
    from pydantic import ValidationError

    from jigworks.home import LeasesConfig

    assert LeasesConfig(idle="45m").idle == "45m"
    assert LeasesConfig(idle=None).idle is None
    with pytest.raises(ValidationError):
        LeasesConfig(idle="30 min")


def test_hold_needs_a_daemon_and_piped_code_runs_in_the_shell(home, fake_lab, tmp_path):
    from typer.testing import CliRunner

    from jigworks.cli import app as cli

    inv = ["--inventory", str(FIXTURES / "fake_lab"), "--home", str(home.root)]
    r = CliRunner().invoke(cli, ["lab", "lease", "nrf-a", "--hold", *inv])
    assert r.exit_code == 2 and "--hold needs a daemon" in r.output
    out = tmp_path / "ran"
    code = f"open({str(out)!r}, 'w').write('yes')\n"
    r = CliRunner().invoke(cli, ["lab", "lease", "nrf-a", *inv], input=code)
    assert r.exit_code == 0, r.output
    assert out.read_text() == "yes" and "lease ended" in r.output


def test_a_station_open_in_a_shell_isnt_driven_from_another_terminal(tmp_path):
    import typer

    from jigworks.cli.lab_drive import _open_held

    for agent in (False, True):
        rec = {"station": "lab/a", "coordinator": "unix:/x.sock", "agent": agent, "shell": True}
        with pytest.raises(typer.Exit):
            _open_held(rec, None, tmp_path, "me", False)
